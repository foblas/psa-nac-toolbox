#include "media.h"
#include "hash.h"

#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define AM_NAME "com.contiautomotive.Multimedia.AudioManager"
#define AM_PATH "/com/contiautomotive/Multimedia/AudioManager"
#define AM_IFACE "org.genivi.audiomanager.CommandInterface"
#define AAP_NAME "com.contiautomotive.AAPService"
#define AAP_MEDIA AAP_NAME ".Media"
#define AAP_SYNC AAP_NAME ".ResourceSynchronization"
#define AAP_DEVICE AAP_NAME ".CEDevice"
#define MAIN_SINK_NAME "SINK_MAIN_INTERN"
#define AM_CONNECTED 2       /* am_ConnectionState_e: 1 connecting, 2 connected, 3 disconnecting, 4 disconnected */
#define AAP_STREAM_MEDIA 3   /* newAudioStatus: stream type, ..., 1 active / 2 not */
#define AAP_PLAYING 1        /* newPlaybackStatus: 1 playing, 3 paused */

#define MAX_SOURCES 128
#define MAX_CONNECTIONS 32
#define TEXT 256

/* ---- reading a body by its signature ----------------------------------- */

struct val {
    char t;          /* the D-Bus type code; 'a' for an array (skipped, i = its length) */
    long long i;     /* integers and booleans */
    const char *s;   /* strings (into the message) */
};
#define MAX_VALS 32

static const char *type_end(const char *sig)
{
    if (*sig == 'a')
        return type_end(sig + 1);
    if (*sig == '(' || *sig == '{') {
        char close = *sig == '(' ? ')' : '}';
        sig++;
        while (*sig && *sig != close)
            sig = type_end(sig);
        return *sig ? sig + 1 : sig;
    }
    return *sig ? sig + 1 : sig;
}

static size_t alignment(char t)
{
    switch (t) {
    case 'n': case 'q': return 2;
    case 'b': case 'i': case 'u': case 's': case 'o': case 'a': case 'h': return 4;
    case 'x': case 't': case 'd': case '(': case '{': return 8;
    default: return 1;
    }
}

static const unsigned char *take(struct rd *r, size_t count)
{
    if (r->bad || count > r->n - r->i) {
        r->bad = 1;
        return NULL;
    }
    const unsigned char *p = r->d + r->i;
    r->i += count;
    return p;
}

/* Reads one complete type at *sig into v (structs flattened), advancing both */
static void read_value(struct rd *r, const char **sig, struct val *v, int *nv)
{
    char t = **sig;
    struct val one = {.t = t};
    dbus_align(r, alignment(t));
    switch (t) {
    case 'y': {
        const unsigned char *p = take(r, 1);
        one.i = p ? *p : 0;
        break;
    }
    case 'n': case 'q': {
        const unsigned char *p = take(r, 2);
        unsigned u = p ? (unsigned)p[0] | (unsigned)p[1] << 8 : 0;
        one.i = t == 'n' ? (long long)(int16_t)u : (long long)u;
        break;
    }
    case 'b': case 'u': case 'h': one.i = dbus_u32(r); break;
    case 'i': one.i = (int32_t)dbus_u32(r); break;
    case 'x': case 't': case 'd': {
        const unsigned char *p = take(r, 8);
        int64_t x = 0;
        if (p)
            memcpy(&x, p, 8);
        one.i = x;
        break;
    }
    case 's': case 'o': one.s = dbus_string(r); break;
    case 'g': {
        const unsigned char *len = take(r, 1);
        one.s = len ? (const char *)take(r, (size_t)*len + 1) : NULL;
        break;
    }
    case '(': case '{':
        (*sig)++;
        while (**sig && **sig != ')' && **sig != '}' && !r->bad)
            read_value(r, sig, v, nv);
        if (**sig)
            (*sig)++;
        return;
    case 'a': {
        size_t count = dbus_u32(r);
        dbus_align(r, alignment((*sig)[1]));
        take(r, count);
        one.i = (long long)count;
        *sig = type_end(*sig);
        if (*nv < MAX_VALS)
            v[(*nv)++] = one;
        return;
    }
    default:  /* variants and the rest: not needed here */
        r->bad = 1;
        return;
    }
    (*sig)++;
    if (*nv < MAX_VALS)
        v[(*nv)++] = one;
}

/* All top-level values of a body, structs flattened; -1 when it doesn't read */
static int read_all(const struct dbus_message *m, struct val *v)
{
    struct rd r = m->body;
    const char *sig = m->signature;
    int nv = 0;
    while (*sig && !r.bad)
        read_value(&r, &sig, v, &nv);
    return r.bad ? -1 : nv;
}

static int is_int(const struct val *v) { return v->t && v->t != 's' && v->t != 'o' && v->t != 'g' && v->t != 'a'; }
static int is_str(const struct val *v) { return (v->t == 's' || v->t == 'o') && v->s; }

/* ---- the state ---------------------------------------------------------- */

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;

static struct { int id; char name[64]; } sources[MAX_SOURCES];
static int source_count;
static int main_sink = -1;   /* SINK_MAIN_INTERN's ID, once known */
static struct { int id, source, sink, state; } connections[MAX_CONNECTIONS];
static int connection_count;

static struct {
    int connection_state;  /* -1 unknown */
    int audio_active;      /* -1 unknown */
    int status_set;
    uint32_t status_ms;
    int state, position, shuffle, repeat, repeat_one;
    char app[TEXT];
    int metadata_set;
    uint32_t metadata_ms;
    char song[TEXT], album[TEXT], artist[TEXT], art[TEXT], playlist[TEXT];
    long long duration, rating;
} aa = {.connection_state = -1, .audio_active = -1};

void media_reset(void)
{
    pthread_mutex_lock(&lock);
    source_count = connection_count = 0;
    main_sink = -1;
    memset(&aa, 0, sizeof aa);
    aa.connection_state = aa.audio_active = -1;
    pthread_mutex_unlock(&lock);
}

static void copy(char *out, const char *in)
{
    snprintf(out, TEXT, "%s", in ? in : "");
}

static void set_connection(int id, int source, int sink, int state)
{
    for (int i = 0; i < connection_count; i++)
        if (connections[i].id == id) {
            if (source >= 0) {
                connections[i].source = source;
                connections[i].sink = sink;
            }
            connections[i].state = state;
            return;
        }
    if (source < 0 || connection_count == MAX_CONNECTIONS)
        return;
    connections[connection_count].id = id;
    connections[connection_count].source = source;
    connections[connection_count].sink = sink;
    connections[connection_count].state = state;
    connection_count++;
}

static void remove_connection(int id)
{
    for (int i = 0; i < connection_count; i++)
        if (connections[i].id == id) {
            connections[i] = connections[--connection_count];
            return;
        }
}

int media_signal(const struct dbus_message *m, uint32_t now)
{
    struct val v[MAX_VALS];
    int n = read_all(m, v);
    if (n < 0)
        return 0;
    int taken = 0;
    pthread_mutex_lock(&lock);
    if (!strcmp(m->interface, AM_IFACE)) {
        if (!strcmp(m->member, "NewMainConnection") && n >= 5 && is_int(&v[0]) && is_int(&v[4])) {
            set_connection((int)v[0].i, (int)v[1].i, (int)v[2].i, (int)v[4].i);
            taken = 1;
        } else if (!strcmp(m->member, "MainConnectionStateChanged") && n >= 2 && is_int(&v[0]) && is_int(&v[1])) {
            set_connection((int)v[0].i, -1, -1, (int)v[1].i);
            taken = 1;
        } else if (!strcmp(m->member, "RemovedMainConnection") && n >= 1 && is_int(&v[0])) {
            remove_connection((int)v[0].i);
            taken = 1;
        }
    } else if (!strcmp(m->interface, AAP_MEDIA)) {
        if (!strcmp(m->member, "newPlaybackMetadata") && n >= 7) {
            /* s deviceID, s song, s album, s artist, s art, s playlist, u duration, u rating */
            copy(aa.song, is_str(&v[1]) ? v[1].s : "");
            copy(aa.album, is_str(&v[2]) ? v[2].s : "");
            copy(aa.artist, is_str(&v[3]) ? v[3].s : "");
            copy(aa.art, is_str(&v[4]) ? v[4].s : "");
            copy(aa.playlist, is_str(&v[5]) ? v[5].s : "");
            aa.duration = is_int(&v[6]) ? v[6].i : -1;
            aa.rating = n > 7 && is_int(&v[7]) ? v[7].i : -1;
            aa.metadata_set = 1;
            aa.metadata_ms = now;
            taken = 1;
        } else if (!strcmp(m->member, "newPlaybackStatus") && n >= 7 && is_int(&v[1])) {
            /* s deviceID, i state, s app, u position, b shuffle, b repeat, b repeat_one */
            aa.state = (int)v[1].i;
            copy(aa.app, is_str(&v[2]) ? v[2].s : "");
            aa.position = (int)v[3].i;
            aa.shuffle = v[4].i != 0;
            aa.repeat = v[5].i != 0;
            aa.repeat_one = v[6].i != 0;
            aa.status_set = 1;
            aa.status_ms = now;
            taken = 1;
        }
    } else if (!strcmp(m->interface, AAP_SYNC)) {
        if (!strcmp(m->member, "newAudioStatus") && n >= 4 && is_int(&v[1]) && is_int(&v[3])) {
            if (v[1].i == AAP_STREAM_MEDIA)
                aa.audio_active = v[3].i == 1;
            taken = 1;
        }
    } else if (!strcmp(m->interface, AAP_DEVICE)) {
        if (!strcmp(m->member, "newConnectionState") && n >= 3 && is_int(&v[2])) {
            aa.connection_state = (int)v[2].i;
            taken = 1;
        }
    }
    pthread_mutex_unlock(&lock);
    return taken;
}

/* "na(...)": the result, then each element's values (flattened) to each() */
static int read_list(const struct dbus_message *reply, void (*each)(const struct val *v, int n))
{
    const char *sig = reply->signature;
    if (sig[0] != 'n' || sig[1] != 'a' || sig[2] != '(')
        return 0;
    struct rd r = reply->body;
    struct val v[MAX_VALS];
    int nv = 0;
    const char *s = sig;
    read_value(&r, &s, v, &nv);  /* the result */
    if (r.bad || v[0].i != 0)
        return 0;
    struct rd array = dbus_array(&r, 8);
    while (!array.bad && array.i < array.n) {
        const char *element = sig + 2;
        nv = 0;
        read_value(&array, &element, v, &nv);
        if (array.bad)
            break;
        each(v, nv);
    }
    return !array.bad && !r.bad;
}

static void each_source(const struct val *v, int n)
{
    if (n < 2 || !is_int(&v[0]) || !is_str(&v[1]) || source_count == MAX_SOURCES)
        return;
    sources[source_count].id = (int)v[0].i;
    snprintf(sources[source_count].name, sizeof sources[0].name, "%s", v[1].s);
    source_count++;
}

static void each_sink(const struct val *v, int n)
{
    if (n >= 2 && is_int(&v[0]) && is_str(&v[1]) && !strcmp(v[1].s, MAIN_SINK_NAME))
        main_sink = (int)v[0].i;
}

static void each_connection(const struct val *v, int n)
{
    if (n >= 5 && is_int(&v[0]))
        set_connection((int)v[0].i, (int)v[1].i, (int)v[2].i, (int)v[4].i);
}

static void each_nothing(const struct val *v, int n)
{
    (void)v;
    (void)n;
}

/* A list replaces what was known only when the whole reply reads */
int media_sources(const struct dbus_message *reply)
{
    if (!read_list(reply, each_nothing))
        return 0;
    pthread_mutex_lock(&lock);
    source_count = 0;
    read_list(reply, each_source);
    pthread_mutex_unlock(&lock);
    return 1;
}

int media_sinks(const struct dbus_message *reply)
{
    pthread_mutex_lock(&lock);
    int ok = read_list(reply, each_sink);
    pthread_mutex_unlock(&lock);
    return ok;
}

int media_connections(const struct dbus_message *reply)
{
    if (!read_list(reply, each_nothing))
        return 0;
    pthread_mutex_lock(&lock);
    connection_count = 0;
    read_list(reply, each_connection);
    pthread_mutex_unlock(&lock);
    return 1;
}

/* ---- the reply ---------------------------------------------------------- */

struct out { char *p; size_t n, size; };

static void put(struct out *o, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void put(struct out *o, const char *fmt, ...)
{
    if (!o->p)
        return;
    va_list ap;
    va_start(ap, fmt);
    int k = vsnprintf(o->p + o->n, o->size - o->n, fmt, ap);
    va_end(ap);
    if (k < 0 || (size_t)k >= o->size - o->n) {
        free(o->p);
        o->p = NULL;
        return;
    }
    o->n += (size_t)k;
}

/* A JSON string, or null for "" when null_empty */
static void put_str(struct out *o, const char *s, int null_empty)
{
    if (null_empty && !*s) {
        put(o, "null");
        return;
    }
    put(o, "\"");
    for (const unsigned char *c = (const unsigned char *)s; *c && o->p; c++) {
        if (*c == '"' || *c == '\\')
            put(o, "\\%c", *c);
        else if (*c < 0x20)
            put(o, "\\u%04x", *c);
        else
            put(o, "%c", *c);
    }
    put(o, "\"");
}

/* The source connected to the main sink (-1: none known) and its name ("" when
 * unknown); with the lock held */
static int main_source(const char **name)
{
    int source = -1;
    for (int i = 0; i < connection_count; i++)
        if (connections[i].state == AM_CONNECTED && (main_sink < 0 ? connections[i].sink == 1 :
                                                     connections[i].sink == main_sink))
            source = connections[i].source;
    *name = "";
    for (int i = 0; source >= 0 && i < source_count; i++)
        if (sources[i].id == source)
            *name = sources[i].name;
    return source;
}

static int is_android_auto(const char *name) { return !strncmp(name, "SRC_AAP", 7); }

void media_now(struct media_now *out)
{
    memset(out, 0, sizeof *out);
    pthread_mutex_lock(&lock);
    const char *name;
    out->android_auto = main_source(&name) >= 0 && is_android_auto(name);
    out->metadata = aa.metadata_set;
    if (aa.metadata_set) {
        snprintf(out->song, sizeof out->song, "%s", aa.song);
        snprintf(out->artist, sizeof out->artist, "%s", aa.artist);
        snprintf(out->album, sizeof out->album, "%s", aa.album);
    }
    pthread_mutex_unlock(&lock);
}

char *media_reply(uint32_t now)
{
    struct out o = {.size = 8192};
    o.p = malloc(o.size);
    pthread_mutex_lock(&lock);
    const char *name;
    int source = main_source(&name);
    put(&o, "{\"ok\":true,\"data\":{\"source\":");
    if (source < 0) {
        put(&o, "null");
    } else {
        put(&o, "{\"id\":%d,\"name\":", source);
        put_str(&o, name, 1);
        put(&o, ",\"androidAuto\":%s}", is_android_auto(name) ? "true" : "false");
    }
    put(&o, ",\"androidAuto\":{\"connectionState\":");
    aa.connection_state < 0 ? put(&o, "null") : put(&o, "%d", aa.connection_state);
    put(&o, ",\"audioActive\":%s", aa.audio_active < 0 ? "null" : aa.audio_active ? "true" : "false");
    if (aa.status_set) {
        put(&o, ",\"playing\":%s,\"state\":%d,\"app\":", aa.state == AAP_PLAYING ? "true" : "false", aa.state);
        put_str(&o, aa.app, 1);
        put(&o, ",\"positionSec\":%d,\"shuffle\":%s,\"repeat\":%s,\"repeatOne\":%s,\"statusAgeMs\":%u",
            aa.position, aa.shuffle ? "true" : "false", aa.repeat ? "true" : "false",
            aa.repeat_one ? "true" : "false", (unsigned)(now - aa.status_ms));
    } else {
        put(&o, ",\"playing\":null,\"state\":null,\"app\":null,\"positionSec\":null,\"shuffle\":null,"
                "\"repeat\":null,\"repeatOne\":null,\"statusAgeMs\":null");
    }
    if (aa.metadata_set) {
        put(&o, ",\"song\":");
        put_str(&o, aa.song, 1);
        put(&o, ",\"artist\":");
        put_str(&o, aa.artist, 1);
        put(&o, ",\"album\":");
        put_str(&o, aa.album, 1);
        put(&o, ",\"playlist\":");
        put_str(&o, aa.playlist, 1);
        aa.duration < 0 ? put(&o, ",\"durationSec\":null") : put(&o, ",\"durationSec\":%lld", aa.duration);
        put(&o, ",\"art\":");
        put_str(&o, aa.art, 1);
        put(&o, ",\"metadataAgeMs\":%u", (unsigned)(now - aa.metadata_ms));
    } else {
        put(&o, ",\"song\":null,\"artist\":null,\"album\":null,\"playlist\":null,\"durationSec\":null,"
                "\"art\":null,\"metadataAgeMs\":null");
    }
    put(&o, "}}}");
    pthread_mutex_unlock(&lock);
    return o.p;
}

/* The latest cover, when it is a file straight in dir (the path comes from a
 * bus signal: nothing else is read) */
char *media_art_reply(const char *dir)
{
    char path[TEXT];
    pthread_mutex_lock(&lock);
    copy(path, aa.metadata_set ? aa.art : "");
    pthread_mutex_unlock(&lock);
    if (!dir)
        dir = MEDIA_ART_DIR;

    size_t d = strlen(dir);
    const char *name = path + d + 1;
    int inside = path[0] && !strncmp(path, dir, d) && path[d] == '/' && name[0] && name[0] != '.' &&
                 !strchr(name, '/');
    FILE *f = inside ? fopen(path, "rb") : NULL;
    unsigned char *png = f ? malloc(MEDIA_ART_MAX + 1) : NULL;
    size_t n = png ? fread(png, 1, MEDIA_ART_MAX + 1, f) : 0;
    if (f)
        fclose(f);

    static const unsigned char signature[8] = {0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'};
    int ok = png && n >= 24 && n <= MEDIA_ART_MAX && !memcmp(png, signature, 8);
    struct out o = {.size = (ok ? 4 * ((n + 2) / 3) : 0) + 2 * TEXT + 200};
    o.p = malloc(o.size);
    put(&o, "{\"ok\":true,\"data\":{\"art\":");
    put_str(&o, path, 1);
    if (ok) {
        unsigned w = (unsigned)png[16] << 24 | (unsigned)png[17] << 16 | (unsigned)png[18] << 8 | png[19];
        unsigned h = (unsigned)png[20] << 24 | (unsigned)png[21] << 16 | (unsigned)png[22] << 8 | png[23];
        put(&o, ",\"type\":\"image/png\",\"width\":%u,\"height\":%u,\"bytes\":%zu,\"png\":\"", w, h, n);
        if (o.p) {
            base64(png, n, o.p + o.n);
            o.n += strlen(o.p + o.n);
        }
        put(&o, "\"}}");
    } else {
        put(&o, ",\"png\":null}}");
    }
    free(png);
    return o.p;
}

/* ---- the listener ------------------------------------------------------- */

static uint32_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + ts.tv_nsec / 1000000u);
}

/* The three lists; 0 when all came */
static int read_lists(struct dbus_bus *command)
{
    static const struct { const char *member; int (*take)(const struct dbus_message *); } lists[] = {
        {"GetListMainSources", media_sources},
        {"GetListMainSinks", media_sinks},
        {"GetListMainConnections", media_connections},
    };
    int ok = 1;
    for (size_t i = 0; i < sizeof lists / sizeof lists[0]; i++) {
        struct dbus_message reply;
        if (dbus_call(command, AM_NAME, AM_PATH, AM_IFACE, lists[i].member, NULL, NULL, &reply) != 0) {
            ok = 0;
            continue;
        }
        if (!lists[i].take(&reply))
            ok = 0;
        dbus_free(&reply);
    }
    return ok ? 0 : -1;
}

static void *listener(void *arg)
{
    (void)arg;
    int said = 0;
    for (;;) {
        struct dbus_bus events = {.fd = -1}, command = {.fd = -1};
        if (dbus_open(&events) == 0 && dbus_open(&command) == 0 &&
            dbus_add_match(&events, "type='signal',sender='" AAP_NAME "'") == 0 &&
            dbus_add_match(&events, "type='signal',interface='" AM_IFACE "',path='" AM_PATH "'") == 0) {
            /* signals first, then the lists: a change in between is in both */
            int lists = read_lists(&command);
            if (!said || lists == 0)
                fprintf(stderr, "media: listening%s\n", lists == 0 ? "" : " (audio manager not answering yet)");
            said = 1;
            uint32_t retry = now_ms() + MEDIA_RETRY_MS;
            for (;;) {
                struct dbus_message m;
                int got = dbus_read(&events, &m, 1000);
                if (got < 0)
                    break;
                if (got == 1) {
                    if (m.type == 4)
                        media_signal(&m, now_ms());
                    dbus_free(&m);
                }
                if (lists != 0 && (int32_t)(now_ms() - retry) >= 0) {
                    lists = read_lists(&command);
                    retry = now_ms() + MEDIA_RETRY_MS;
                    if (lists == 0)
                        fprintf(stderr, "media: audio manager answered\n");
                }
            }
            fprintf(stderr, "media: bus connection lost, reconnecting\n");
        }
        dbus_close(&events);
        dbus_close(&command);
        usleep(MEDIA_RETRY_MS * 1000);
    }
    return NULL;
}

void media_start(void)
{
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 128 * 1024);
    pthread_t t;
    if (pthread_create(&t, &attr, listener, NULL) != 0)
        fprintf(stderr, "media: no thread\n");
    pthread_attr_destroy(&attr);
}
