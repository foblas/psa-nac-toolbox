/* libnac-aanav.so: hands Android Auto's turn-by-turn data out of the NAC's
 * projection service.
 *
 * The service (/usr/bin/conn_AndroidAutoProjection.out) gives Cinemo a table of
 * callbacks but leaves fnNavigationNextTurn (+0x68) and
 * fnNavigationNextTurnDistance (+0x6c) NULL, so Cinemo never registers the
 * navigation endpoint and the phone never sends turns (see ANDROID_AUTO.md).
 * Loaded into that service with LD_PRELOAD, this library:
 *
 *  1. wraps CinemoCreateAndroidAuto (libNmeSDK.so) and gives the new object a
 *     copy of its vtable with our SetCallbacks (slot +0x18);
 *  2. in SetCallbacks, fills the two empty entries with our functions before
 *     passing the table on (Cinemo keeps a pointer to it, and checks it at
 *     every link start);
 *  3. sends each turn and distance as one JSON datagram to /tmp/nac-aanav.sock
 *     (dropped when nobody listens) and, with LOG=1 in CONF_PATH, appends it
 *     to /tmp/nac-aanav.log (its own status notes always go there);
 *  4. with NAC_AANAV_START=1 in its environment, asks the phone to start the
 *     feed (ICinemoAndroidAutoNavigation::Start) after each navigation focus
 *     request, from a thread of its own, since the service never does;
 *  5. with NAC_AANAV_IMAGE=1, asks the phone for its turn pictures: it wraps
 *     CinemoCreateMetapool and, where the service stores the HMI's navigation
 *     configuration in the pool (SetValue, slot +0x3c; type 2 "enum", no
 *     size), passes on type 1 "image", IMAGE_SIZE x IMAGE_SIZE, 32 bits. The
 *     phone reads it at its next connect and then sends a PNG with every turn
 *     (the enums too); the latest is kept in IMAGE_PATH.
 *  6. with NAC_AANAV_LANES=1 (an experiment, off by default), reports protocol
 *     1.6 instead of 1.5, so the phone sends lane guidance; it then sends its
 *     turns as 0x8006/0x8007 only, which this library decodes (navpb.c) into
 *     the same turn and distance objects, with the lanes added (see "lanes"
 *     below). With LOG=1 every navigation message is also logged raw. At 1.6 the phone
 *     also waits 2 minutes for the car before its Bluetooth pairing step, so
 *     the hook hands the service the pairing request itself, with the phone
 *     remembered from the last real one ("Bluetooth at 1.6" below).
 *
 * It changes nothing else: every other call goes to the real functions. It is
 * a no-op in any process other than the projection service, and when
 * /Data/mnt-wt/custom/aanav.disabled exists.
 *
 * Linked against the NAC's own libc, libdl and libpthread (stubs at build
 * time, see the Makefile), so it can live inside a firmware process. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <link.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "navpb.h"

#ifndef VERSION
#define VERSION "dev"
#endif

#define SOCK_PATH "/tmp/nac-aanav.sock"
#define LOG_PATH "/tmp/nac-aanav.log"
#define LOG_MAX (512 * 1024)   /* then it becomes LOG_PATH.1 and a new one starts */
#define CONF_PATH "/Data/mnt-wt/custom/etc/aanav.conf"
#define CONF_CHECK_MS 3000     /* how often LOG is read again */
#define DISABLED_PATH "/Data/mnt-wt/custom/aanav.disabled"
#define SERVICE_COMM "conn_AndroidAut" /* /proc/self/comm is cut at 15 */

/* Offsets, from the decompiled service and Cinemo (ANDROID_AUTO.md) */
#define VT_QUERYINTERFACE 2 /* ICinemoAndroidAuto: +0x08 */
#define VT_RELEASE 1        /* +0x04 */
#define VT_SETCALLBACKS 6   /* +0x18 */
#define VT_NAV_START 5      /* ICinemoAndroidAutoNavigation: +0x14 */
/* SetCallbacks(self, a1, table): the table the service built, without the
 * context word Cinemo puts first (Cinemo's own offsets are 4 more) */
#define CB_FOCUS (0x14 / 4)
#define CB_DISCOVERY (0x18 / 4) /* serviceDiscoveryRequest: NULL in the service's table */
#define CB_NEXTTURN (0x64 / 4)
#define CB_DISTANCE (0x68 / 4)

#define VT_COPY 64 /* slots copied: more than ICinemoAndroidAuto has */

typedef int (*create_fn)(void **out);
typedef int (*generic_fn)(void *self, void *a, void *b, void *c);
typedef int (*qi_fn)(void *self, void **out, unsigned iid);
typedef int (*start_fn)(void *self);
typedef void (*focus_fn)(void *ctx, void *a, void *b, void *c);

static int g_active = -1;           /* -1 unknown, 0 pass through, 1 hook */
static void *g_aa;                  /* the ICinemoAndroidAuto object */
static void **g_orig_vt;            /* its own vtable */
static void *g_vt[2 + VT_COPY];     /* our copy, with the 2 header words */
static generic_fn g_real_setcb;
static focus_fn g_orig_focus;
static int g_start_enabled;
static int g_image_enabled;
static int g_lanes_enabled;
static void lanes_patch(void);
static int g_sock = -1;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

/* ---- output ------------------------------------------------------------ */

static long now_ms(void);

/* LOG=1 in the settings file: log the directions, which have the streets of the
 * route in them. Off by default. Read here and not passed in the environment, so
 * switching it doesn't restart the service under a connected phone. The last
 * line counts, as everywhere in the file. Called with g_lock held. */
static int logging(void)
{
    static int on;
    static long checked;
    static char buf[8192];
    long now = now_ms();

    if (checked && now - checked < CONF_CHECK_MS)
        return on;
    checked = now;
    on = 0;
    int fd = open(CONF_PATH, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return on;
    int n = (int)read(fd, buf, sizeof buf - 1);
    close(fd);
    buf[n > 0 ? n : 0] = 0;
    for (const char *p = buf; *p;) {
        while (*p == ' ' || *p == '\t')
            p++;
        if (!strncmp(p, "LOG", 3)) {
            p += 3;
            while (*p == ' ' || *p == '\t')
                p++;
            if (*p == '=') {
                p++;
                while (*p == ' ' || *p == '\t')
                    p++;
                if (*p == '0' || *p == '1')
                    on = *p == '1';
            }
        }
        while (*p && *p != '\n')
            p++;
        if (*p)
            p++;
    }
    return on;
}

/* Opens a log for appending. One that has reached max bytes is renamed to old
 * first (in place of the previous one), so the newest entries are always there
 * and the two take at most twice max of the NAC's memory. */
static int open_log(const char *path, const char *old, long max)
{
    int fd = open(path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    if (fd >= 0 && lseek(fd, 0, SEEK_END) >= max && rename(path, old) == 0) {
        close(fd);
        fd = open(path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
    }
    return fd;
}

/* keep: also log it with LOG off */
static void out_raw(const char *line, int n, int keep)
{
    struct sockaddr_un a;
    int fd;

    if (g_sock < 0)
        g_sock = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (g_sock >= 0) {
        memset(&a, 0, sizeof a);
        a.sun_family = AF_UNIX;
        strcpy(a.sun_path, SOCK_PATH);
        sendto(g_sock, line, n, MSG_DONTWAIT, (struct sockaddr *)&a, sizeof a);
    }
    if (!keep && !logging())
        return;
    fd = open_log(LOG_PATH, LOG_PATH ".1", LOG_MAX);
    if (fd >= 0) {
        if (write(fd, line, n) == n && write(fd, "\n", 1) != 1)
            n = 0;  /* a full /tmp: nothing to be done here */
        close(fd);
    }
}

static long now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000L + t.tv_nsec / 1000000L;
}

/* One JSON object: {"t":<ms>,"type":"<type>",<rest>} */
static void emit(const char *type, const char *fmt, ...)
{
    char line[1024];
    int n;
    va_list ap;

    n = snprintf(line, sizeof line, "{\"t\":%ld,\"type\":\"%s\"", now_ms(), type);
    if (fmt && n < (int)sizeof line - 2) {
        line[n++] = ',';
        va_start(ap, fmt);
        n += vsnprintf(line + n, sizeof line - n, fmt, ap);
        va_end(ap);
    }
    if (n > (int)sizeof line - 2)
        n = sizeof line - 2;
    line[n++] = '}';
    line[n] = 0;
    pthread_mutex_lock(&g_lock);
    out_raw(line, n, strcmp(type, "turn") && strcmp(type, "distance"));
    pthread_mutex_unlock(&g_lock);
}

/* JSON string content: quotes, backslashes and control characters escaped */
static void json_escape(char *dst, int size, const char *src)
{
    int n = 0;

    for (; src && *src && n < size - 7; src++) {
        unsigned char c = (unsigned char)*src;
        if (c == '"' || c == '\\') {
            dst[n++] = '\\';
            dst[n++] = c;
        } else if (c < 0x20) {
            n += snprintf(dst + n, size - n, "\\u%04x", c);
        } else {
            dst[n++] = c;
        }
    }
    dst[n] = 0;
}

/* ---- the callbacks the service left out --------------------------------- */

/* The last two are the angle of the exit (degrees, counter-clockwise from the
 * entry for a right-hand-traffic roundabout) and the exit number, in that
 * order: 1st, 2nd and 3rd exits came as 90/1, 180/2 and 270/3 (bench,
 * 2026-11-30). */
/* The turn's picture, when the phone sends one (navigationType 1, "image"):
 * the latest one in IMAGE_PATH, written (through a temporary file and a
 * rename) only when it changes; image_seq counts the changes. */
#define IMAGE_PATH "/tmp/nac-aanav-turn.img"
#define IMAGE_MAX (256 * 1024)
static unsigned char g_image[IMAGE_MAX];
static int g_image_len, g_image_seq;

static void save_image(const void *image, int len)
{
    if (!image || len <= 0 || len > IMAGE_MAX || (len == g_image_len && !memcmp(g_image, image, (size_t)len)))
        return;
    int fd = open(IMAGE_PATH ".new", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0)
        return;
    int ok = write(fd, image, (size_t)len) == len;
    close(fd);
    if (ok && rename(IMAGE_PATH ".new", IMAGE_PATH) == 0) {
        memcpy(g_image, image, (size_t)len);
        g_image_len = len;
        g_image_seq++;
    }
}

static void on_next_turn(void *ctx, const char *road, int side, int event, const void *image,
                         int image_len, int turn_angle, int turn_number)
{
    char esc[512];

    (void)ctx;
    save_image(image, image_len);
    json_escape(esc, sizeof esc, road);
    emit("turn", "\"road\":\"%s\",\"side\":%d,\"event\":%d,\"number\":%d,\"angle\":%d,\"imageLen\":%d,"
         "\"imageSeq\":%d",
         esc, side, event, turn_number, turn_angle, image ? image_len : 0, g_image_seq);
}

static void on_distance(void *ctx, int meters, int seconds, int display_e3, int display_unit)
{
    (void)ctx;
    emit("distance", "\"meters\":%d,\"seconds\":%d,\"display\":%d,\"unit\":%d", meters, seconds,
         display_e3, display_unit);
}

/* ---- starting the feed ------------------------------------------------- */

static void *start_thread(void *arg)
{
    void *nav = NULL;
    unsigned *iid;
    int rc;

    (void)arg;
    usleep(500 * 1000); /* out of Cinemo's callback, and after the focus change */
    iid = dlsym(RTLD_DEFAULT, "_ZN28ICinemoAndroidAutoNavigation3iidE");
    if (!iid || !g_aa) {
        emit("status", "\"msg\":\"start: no navigation IID or object\"");
        return NULL;
    }
    rc = ((qi_fn)g_orig_vt[VT_QUERYINTERFACE])(g_aa, &nav, *iid);
    if (rc != 0 || !nav) {
        emit("status", "\"msg\":\"start: QueryInterface failed\",\"rc\":%d", rc);
        return NULL;
    }
    rc = ((start_fn)(*(void ***)nav)[VT_NAV_START])(nav);
    emit("status", "\"msg\":\"start\",\"rc\":%d", rc);
    ((int (*)(void *))(*(void ***)nav)[VT_RELEASE])(nav);
    return NULL;
}

static void on_focus(void *ctx, void *a, void *b, void *c)
{
    pthread_t t;
    pthread_attr_t at;

    if (g_orig_focus)
        g_orig_focus(ctx, a, b, c);
    emit("focus", "\"mode\":%d", (int)(long)a);
    if (!g_start_enabled)
        return;
    pthread_attr_init(&at);
    pthread_attr_setdetachstate(&at, PTHREAD_CREATE_DETACHED);
    if (pthread_create(&t, &at, start_thread, NULL) != 0)
        emit("status", "\"msg\":\"start: no thread\"");
    pthread_attr_destroy(&at);
}

/* ---- Bluetooth at 1.6: don't wait 2 minutes for the phone's pairing request -- */

/* The NAC shows the projection only after the phone's BluetoothPairingRequest
 * (the service's pairing callback, CAAPPhoneController::
 * initiateBTPairingAndSetVideoFocusProjected). Android Auto (18.1, decompiled)
 * holds that request back on purpose when the head unit reports 1.6 or later,
 * the link is wireless (connection type 2: a wireless adapter such as the
 * bench's, or the NAC's own wireless Android Auto) and the phone is already
 * bonded with the car: it then waits in STATE_REQUESTING_CAR_PAIRING_PREPARATION
 * for its 2-minute timeout, and nothing the car sends ends that wait (CAR_READY
 * comes only from the answer to a request it sent; an unsolicited 0x8002 is
 * dropped as "Have not sent pairing request"). So every such 1.6 start took 2
 * minutes longer (bench, 2026-12-11; ANDROID_AUTO.md).
 *
 * With LANES on, the hook therefore hands the service a pairing request itself:
 * it wraps the service's callback (Cinemo calls it as fn(ctx, address, method)
 * from table +0x3c) and remembers, in PHONE_PATH, the address of every real
 * request under the phone's key: the label and device name it sent in its
 * service discovery request. When no request has come INJECT_S seconds after a
 * service discovery and the phone's key is remembered, it calls the service's
 * callback with that phone's address. The phone's own request still comes 2
 * minutes later and is passed on as usual. A phone not remembered yet (its
 * first 1.6 connect), or one without a key, gets nothing injected: the hook
 * never hands the service another phone's address. */
#define CB_PAIRING (0x3c / 4)
#define INJECT_S 5
#define PHONE_PATH "/Data/mnt-wt/custom/var/aanav-phones"
#define ADDR_MAX 32
#define KEY_MAX 96
#define PHONES_MAX 8
typedef void (*pairing_fn)(void *ctx, const char *address, int method);
struct phone { char addr[ADDR_MAX]; int method; char key[KEY_MAX]; };
static pairing_fn g_svc_pairing;
static void *g_ctx;                 /* Cinemo's context word, the same for every callback */
static volatile int g_session;      /* counts service discoveries */
static volatile int g_request_session; /* the session of the last real pairing request */
static char g_key[KEY_MAX];         /* the current session's phone, "" if unknown */
static struct phone g_phones[PHONES_MAX]; /* most recent first */
static int g_nphones;

/* A COW std::string's data as Cinemo hands it out: length at -12, capacity at
 * -8, NUL-terminated. Returns the length, or -1 when p doesn't look like one. */
static int cow_len(const char *p)
{
    if ((unsigned long)p < 0x10000UL)
        return -1;
    const int *h = (const int *)p - 3;
    if (h[0] < 0 || h[0] > h[1] || h[0] > 255 || p[h[0]])
        return -1;
    return h[0];
}

/* label|name with only printable characters, spaces as '_': fit for a line of PHONE_PATH */
static void make_key(char *key, const char *label, const char *name)
{
    int n = 0;
    const char *parts[2] = {label, name};
    for (int i = 0; i < 2; i++) {
        if (i)
            key[n++] = '|';
        for (const char *s = parts[i]; s && *s && n < KEY_MAX - 2; s++)
            key[n++] = (*s == ' ') ? '_' : (*s > ' ' && *s < 0x7f && *s != '|') ? *s : '?';
    }
    key[n] = 0;
    if (!strcmp(key, "|"))
        key[0] = 0;  /* neither sent */
}

/* PHONE_PATH: one phone a line, "<address> <method> <key>", most recent first */
static void phones_load(void)
{
    static char buf[PHONES_MAX * (ADDR_MAX + KEY_MAX + 16)];
    int fd = open(PHONE_PATH, O_RDONLY | O_CLOEXEC), n;
    if (fd < 0)
        return;
    n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0)
        return;
    buf[n] = 0;
    pthread_mutex_lock(&g_lock);
    g_nphones = 0;
    for (char *line = buf; *line && g_nphones < PHONES_MAX;) {
        char *end = line, *f[3] = {line, NULL, NULL};
        int k = 1;
        while (*end && *end != '\n') {
            if (*end == ' ' && k < 3) {
                *end = 0;
                f[k++] = end + 1;
            }
            end++;
        }
        char *next = *end ? end + 1 : end;
        *end = 0;
        if (k == 3 && *f[2] && strlen(f[0]) < ADDR_MAX && strlen(f[2]) < KEY_MAX) {
            struct phone *p = &g_phones[g_nphones++];
            int m = 0;
            for (const char *s = f[1]; *s >= '0' && *s <= '9'; s++)
                m = m * 10 + (*s - '0');
            strcpy(p->addr, f[0]);
            p->method = m > 0 ? m : 2;
            strcpy(p->key, f[2]);
        }
        line = next;
    }
    pthread_mutex_unlock(&g_lock);
}

/* g_lock held. Index of the phone with this key, or -1 */
static int phone_find(const char *key)
{
    for (int i = 0; key[0] && i < g_nphones; i++)
        if (!strcmp(g_phones[i].key, key))
            return i;
    return -1;
}

/* Puts (key, address, method) first and writes the file (through a temporary
 * file) when anything changed. */
static void phone_save(const char *key, const char *address, int method)
{
    static char out[PHONES_MAX * (ADDR_MAX + KEY_MAX + 16)];
    int n = 0, fd, ok, i;
    struct phone p;

    if (!key[0] || !address || !*address || strlen(address) >= ADDR_MAX)
        return;
    pthread_mutex_lock(&g_lock);
    i = phone_find(key);
    if (i == 0 && !strcmp(g_phones[0].addr, address) && g_phones[0].method == method) {
        pthread_mutex_unlock(&g_lock);
        return;
    }
    strcpy(p.addr, address);
    p.method = method;
    strcpy(p.key, key);
    if (i < 0)
        i = g_nphones < PHONES_MAX ? g_nphones++ : PHONES_MAX - 1;  /* the oldest goes */
    memmove(&g_phones[1], &g_phones[0], (size_t)i * sizeof p);
    g_phones[0] = p;
    for (i = 0; i < g_nphones; i++)
        n += snprintf(out + n, sizeof out - n, "%s %d %s\n", g_phones[i].addr, g_phones[i].method,
                      g_phones[i].key);
    pthread_mutex_unlock(&g_lock);
    fd = open(PHONE_PATH ".new", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0)
        return;
    ok = write(fd, out, n) == n;
    close(fd);
    if (ok)
        rename(PHONE_PATH ".new", PHONE_PATH);
}

static void on_pairing(void *ctx, const char *address, int method)
{
    char key[KEY_MAX];
    int i;

    g_request_session = g_session;
    pthread_mutex_lock(&g_lock);
    strcpy(key, g_key);
    i = phone_find(key);
    int known = i >= 0 && address && !strcmp(g_phones[i].addr, address);
    pthread_mutex_unlock(&g_lock);
    emit("status", "\"msg\":\"pairing request\",\"method\":%d,\"known\":%d", method, known);
    phone_save(key, address, method);
    if (g_svc_pairing)
        g_svc_pairing(ctx, address, method);
}

static void *inject_thread(void *arg)
{
    int session = (int)(long)arg, method = 0, i;
    char addr[ADDR_MAX] = "";

    sleep(INJECT_S);
    if (session != g_session || g_request_session == session || !g_svc_pairing || !g_ctx)
        return NULL;  /* a newer session, or the phone asked by itself */
    pthread_mutex_lock(&g_lock);
    if ((i = phone_find(g_key)) >= 0) {
        strcpy(addr, g_phones[i].addr);
        method = g_phones[i].method;
    }
    pthread_mutex_unlock(&g_lock);
    if (!addr[0]) {
        emit("status", "\"msg\":\"pairing: phone not remembered yet, nothing injected\"");
        return NULL;
    }
    emit("status", "\"msg\":\"pairing: injected the remembered phone's request\",\"method\":%d", method);
    g_svc_pairing(g_ctx, addr, method);
    return NULL;
}

/* Cinemo: fn(ctx, icon, len, icon, len, icon, len, label, device name), from the
 * phone's ServiceDiscoveryRequest; the last two are std::string data */
static void on_discovery(void *ctx, const char *i1, int n1, const char *i2, int n2, const char *i3, int n3,
                         const char *label, const char *name)
{
    pthread_t t;
    pthread_attr_t at;
    int session = ++g_session;
    char key[KEY_MAX], esc[2 * KEY_MAX];

    (void)i1, (void)i2, (void)i3;
    g_ctx = ctx;
    make_key(key, cow_len(label) >= 0 ? label : NULL, cow_len(name) >= 0 ? name : NULL);
    pthread_mutex_lock(&g_lock);
    strcpy(g_key, key);
    pthread_mutex_unlock(&g_lock);
    json_escape(esc, sizeof esc, key);
    emit("status", "\"msg\":\"service discovery\",\"phone\":\"%s\",\"icons\":[%d,%d,%d]", esc, n1, n2, n3);
    if (!g_lanes_enabled || !g_svc_pairing)
        return;
    pthread_attr_init(&at);
    pthread_attr_setdetachstate(&at, PTHREAD_CREATE_DETACHED);
    if (pthread_create(&t, &at, inject_thread, (void *)(long)session) != 0)
        emit("status", "\"msg\":\"pairing: no thread\"");
    pthread_attr_destroy(&at);
}

/* ---- the hooks ----------------------------------------------------------- */

/* The service's callbacks are small wrappers in its own code, which is loaded at
 * 0x8000..0x987dc (ELF program headers): a table is only touched when its focus
 * entry points there. */
#define SERVICE_TEXT_START 0x8000UL
#define SERVICE_TEXT_END 0x987dcUL
static int in_service_text(const void *p)
{
    unsigned long a = (unsigned long)p;
    return a >= SERVICE_TEXT_START && a < SERVICE_TEXT_END;
}

static int my_setcallbacks(void *self, void *a1, void *table, void *c)
{
    void **t = table;

    /* Only the expected table: focus set (one of the service's wrappers), the two
     * turn entries empty. Anything else is passed on untouched. */
    if (!t || !in_service_text(t[CB_FOCUS]) || t[CB_NEXTTURN] || t[CB_DISTANCE]) {
        emit("status", "\"msg\":\"SetCallbacks: not the expected table, left alone\"");
        return g_real_setcb(self, a1, table, c);
    }
    {
        int filled = 0;
        if (!t[CB_NEXTTURN]) {
            t[CB_NEXTTURN] = (void *)on_next_turn;
            filled |= 1;
        }
        if (!t[CB_DISTANCE]) {
            t[CB_DISTANCE] = (void *)on_distance;
            filled |= 2;
        }
        if (g_lanes_enabled && !t[CB_DISCOVERY] && in_service_text(t[CB_PAIRING])) {
            t[CB_DISCOVERY] = (void *)on_discovery;
            g_svc_pairing = (pairing_fn)t[CB_PAIRING];
            t[CB_PAIRING] = (void *)on_pairing;
            phones_load();
            filled |= 4;
        }
        if (t[CB_FOCUS] && t[CB_FOCUS] != (void *)on_focus) {
            g_orig_focus = (focus_fn)t[CB_FOCUS];
            t[CB_FOCUS] = (void *)on_focus;
        }
        emit("status", "\"msg\":\"SetCallbacks\",\"filled\":%d,\"start\":%d", filled, g_start_enabled);
    }
    if (g_lanes_enabled)
        lanes_patch();  /* if the library wasn't loaded yet at CinemoCreateAndroidAuto */
    return g_real_setcb(self, a1, table, c);
}

/* ---- lanes (experiment, NAC_AANAV_LANES=1) ------------------------------- */

/* Newer Android Auto sends lane guidance in NavigationNotification (0x8006),
 * but only to head units that report protocol 1.6 or later (ANDROID_AUTO.md,
 * "Lane guidance"). Cinemo's libNmeAndroidAuto.so (42.01) reports 1.5 and its
 * navigation endpoint drops anything but 0x8003-0x8005. With the switch on:
 *  - the version request's minor (the "mov r2, #5" in its two builders) is
 *    patched to LANES_MINOR;
 *  - the endpoint's dispatch (a vtable slot) goes through ours, which logs
 *    every navigation message to RAW_LOG_PATH (with LOG=1), decodes 0x8006/0x8007 itself
 *    (Cinemo would drop them) and passes everything else on.
 *  - the message router goes through ours: what Cinemo can't read no longer
 *    ends the session (my_route, below).
 * Every address is checked against the expected bytes first: with any other
 * build of the library nothing is patched. */
#define NME_AA_LIB "libNmeAndroidAuto.so"
#define LANES_MINOR 6
#define VERSION_MOV_1 0x61754UL       /* e3a02005: mov r2, #5 */
#define VERSION_MOV_2 0x6180cUL
#define VERSION_MOV_INSN 0xe3a02005U
#define NAV_DISPATCH 0x6c48cUL        /* starts with ldr r3, [r3, #4]; movw r1, #0x8004 */
#define NAV_DISPATCH_SLOT 0x17919cUL  /* in .data.rel.ro (file offset 0x17119c) */
#define RAW_LOG_PATH "/tmp/nac-aanav-raw.log"
#define RAW_LOG_MAX (2 * 1024 * 1024)  /* then RAW_LOG_PATH.1, as LOG_MAX */
#define RAW_HEX_MAX 1500              /* bytes of a payload logged as hex */

typedef int (*dispatch_fn)(void *self, void *a1, unsigned type, void *msg);
static dispatch_fn g_real_dispatch;

struct find_lib { unsigned long base; };
static int find_lib_cb(struct dl_phdr_info *info, size_t size, void *data)
{
    (void)size;
    const char *name = info->dlpi_name;
    size_t n = name ? strlen(name) : 0, k = strlen(NME_AA_LIB);
    if (n >= k && !strcmp(name + n - k, NME_AA_LIB)) {
        ((struct find_lib *)data)->base = info->dlpi_addr;
        return 1;
    }
    return 0;
}

static int make_writable(unsigned long addr, int exec)
{
    long page = sysconf(_SC_PAGESIZE);
    unsigned long start = addr & ~(unsigned long)(page - 1);
    return mprotect((void *)start, (size_t)page, PROT_READ | PROT_WRITE | (exec ? PROT_EXEC : 0));
}

static void raw_log(unsigned type, const unsigned char *p, int len)
{
    static const char hexd[] = "0123456789abcdef";
    char line[128 + 2 * RAW_HEX_MAX];
    int n, shown = len < 0 ? 0 : len;

    if (type == 0x8004 || shown > RAW_HEX_MAX)  /* 0x8004 carries the turn picture */
        shown = type == 0x8004 ? 0 : RAW_HEX_MAX;
    n = snprintf(line, sizeof line, "{\"t\":%ld,\"msg\":%u,\"len\":%d,\"hex\":\"", now_ms(), type, len);
    for (int i = 0; i < shown && p; i++) {
        line[n++] = hexd[p[i] >> 4];
        line[n++] = hexd[p[i] & 15];
    }
    n += snprintf(line + n, sizeof line - n, "\"}\n");
    pthread_mutex_lock(&g_lock);
    int fd = logging() ? open_log(RAW_LOG_PATH, RAW_LOG_PATH ".1", RAW_LOG_MAX) : -1;
    if (fd >= 0) {
        if (write(fd, line, n) != n)
            n = 0;  /* a full /tmp: nothing to be done here */
        close(fd);
    }
    pthread_mutex_unlock(&g_lock);
}

/* At 1.6 the phone sends no 0x8004/0x8005 any more (bench, 2026-12-10): the
 * same "turn" and "distance" objects come from 0x8006/0x8007 instead, with
 * the event and side 0x8004 would have had, plus the 1.6 maneuver and lanes
 * (navpb.h), and the destination's distance and arrival time. */
static void on_notification(const unsigned char *p, int len)
{
    struct navpb_step s;
    char esc[2 * NAVPB_ROAD_MAX];
    int event, side;
    if (!navpb_notification(p, len, &s))
        return;
    navpb_old_event(s.maneuver, &event, &side);
    json_escape(esc, sizeof esc, s.road);
    emit("turn", "\"road\":\"%s\",\"side\":%d,\"event\":%d,\"number\":%d,\"angle\":%d,\"imageLen\":0,"
         "\"imageSeq\":%d,\"maneuver\":%d,\"lanes\":\"%s\"",
         esc, side, event, s.number, s.angle, g_image_seq, s.maneuver, s.lanes);
}

static void on_step_distance(const unsigned char *p, int len)
{
    struct navpb_distance d;
    char eta[2 * NAVPB_TEXT_MAX];
    if (!navpb_distance(p, len, &d))
        return;
    json_escape(eta, sizeof eta, d.eta);
    emit("distance", "\"meters\":%d,\"seconds\":%d,\"display\":%d,\"unit\":%d,\"destMeters\":%d,"
         "\"destSeconds\":%d,\"eta\":\"%s\"",
         d.meters, d.seconds, d.display_e3, d.unit, d.dest_meters, d.dest_seconds, eta);
}

/* The endpoint's dispatch: msg+4 points to a buffer of {data, ?, offset, length};
 * the payload starts 2 bytes after offset (the message type) */
static int my_dispatch(void *self, void *a1, unsigned type, void *msg)
{
    const unsigned char *payload = NULL;
    int len = -1;
    if (msg) {
        unsigned char *buf = *(unsigned char **)((char *)msg + 4);
        if (buf) {
            const unsigned char *data = *(const unsigned char **)buf;
            int off = *(int *)(buf + 8), total = *(int *)(buf + 12);
            if (data && total - off >= 2) {
                payload = data + off + 2;
                len = total - off - 2;
            }
        }
    }
    raw_log(type, payload, len);
    if (type == 0x8006) {  /* Cinemo 1.5 doesn't know them: they are ours */
        on_notification(payload, len);
        return 0;
    }
    if (type == 0x8007) {
        on_step_distance(payload, len);
        return 0;
    }
    /* 1.6's "rerouting" (3) isn't in Cinemo's 1.5 enum: it logs "Failed to parse
     * proto", and the connection broke about a second later, each of the 7 times
     * in the car's logs of 2026-12-16 (ANDROID_AUTO.md, "Rerouting ended the
     * session"). Nothing on the NAC needs it. */
    if (type == 0x8003 && navpb_status(payload, len) > 2) {
        emit("status", "\"msg\":\"navigation status %d kept from Cinemo\"", navpb_status(payload, len));
        return 0;
    }
    return g_real_dispatch(self, a1, type, msg);
}

/* ---- messages Cinemo can't read ------------------------------------------ */

/* Cinemo's MessageRouter gives each message to its channel's endpoint. When that
 * answers -253 (a type it doesn't know, or content its 1.5 definitions can't
 * parse, such as a new value of an enum), the router tells the phone
 * "unexpected message" (type 0xff), and the session is over: that is how the
 * rerouting status ended it. We report 1.6, so any channel can bring something
 * newer. So this function is the router's, with one difference: in a running
 * session such a message is only logged and dropped, and the session goes on.
 *
 * Channel 0 before the phone's service discovery is left as it was: there the
 * answer belongs to a start that went wrong, and the phone may need it. */
#define ROUTE 0x6b908UL             /* MessageRouter::routeMessage(self, channel, msg) */
#define SEND_UNEXPECTED 0x6b87cUL   /* MessageRouter::sendUnexpectedMessage(self, channel) */
#define UNEXPECTED (-253)
#define LDR_PC_NEXT 0xe51ff004U     /* ldr pc, [pc, #-4]: jump to the address in the next word */
#define TYPE_VERSION_RESPONSE 2     /* channel 0: a new link starts */
#define TYPE_DISCOVERY_REQUEST 5
#define DROPPED_LOG_MAX 50          /* log lines per session */

typedef int (*route_fn)(void *self, unsigned channel, void *msg);
typedef void (*unexpected_fn)(void *self, unsigned channel);
static unexpected_fn g_send_unexpected;

static int my_route(void *self, unsigned channel, void *msg)
{
    static int running, dropped;
    unsigned service = ((unsigned char *)self)[channel & 0xff];
    if (service == 0xff)
        return -5;
    void *endpoint = ((void **)self)[0x40 + service];
    if (!endpoint)
        return -4;

    const unsigned char *buf = *(const unsigned char **)((char *)msg + 4);
    const unsigned char *data = *(const unsigned char **)buf + *(const int *)(buf + 8);
    int len = *(const int *)(buf + 12) - *(const int *)(buf + 8);
    void **vt = *(void ***)endpoint;
    int raw = ((const unsigned char *)endpoint)[0x10];  /* it reads the type itself */
    unsigned type = (unsigned)data[0] << 8 | data[1];
    if (channel == 0 && !raw && type == TYPE_VERSION_RESPONSE)
        running = dropped = 0;
    int rc = raw ? ((route_fn)vt[6])(endpoint, channel, msg)
                 : ((dispatch_fn)vt[5])(endpoint, (void *)(unsigned long)channel, type, msg);
    if (channel == 0 && !raw && type == TYPE_DISCOVERY_REQUEST && rc != UNEXPECTED)
        running = 1;
    if (rc != UNEXPECTED)
        return rc;
    if (channel == 0 && !running) {
        g_send_unexpected(self, channel);
        return rc;
    }
    if (dropped++ < DROPPED_LOG_MAX)
        emit("status", "\"msg\":\"message Cinemo can't read, dropped\",\"channel\":%u,\"service\":%u,"
             "\"message\":%u,\"len\":%d", channel, service, type, len - 2);
    return 0;
}

/* Our jump over the router's first two instructions; before any session, so
 * nothing is running in it */
static void route_patch(unsigned long base)
{
    unsigned *route = (unsigned *)(base + ROUTE), *unexpected = (unsigned *)(base + SEND_UNEXPECTED);
    /* its start, the two compares with -253 and the calls of both kinds */
    if (route[0] != 0xe92d4070U || route[1] != 0xe1a04000U || route[2] != 0xe7d00001U ||
        route[0x64 / 4] != 0xe12fff36U || route[0x68 / 4] != 0xe37000fdU ||
        route[0x84 / 4] != 0xe12fff33U || route[0x88 / 4] != 0xe37000fdU ||
        unexpected[0] != 0xe92d4030U || unexpected[1] != 0xe24dd014U) {
        emit("status", "\"msg\":\"router: unexpected library build, left as it is\"");
        return;
    }
    g_send_unexpected = (unexpected_fn)unexpected;
    if (make_writable((unsigned long)route, 1) != 0 || make_writable((unsigned long)(route + 1), 1) != 0) {
        emit("status", "\"msg\":\"router: mprotect failed, left as it is\"");
        return;
    }
    route[1] = (unsigned)(unsigned long)my_route;
    route[0] = LDR_PC_NEXT;
    __builtin___clear_cache((char *)route, (char *)(route + 2));
    emit("status", "\"msg\":\"router: unreadable messages no longer end the session\"");
}

static int g_lanes_patched;
static void lanes_patch(void)
{
    struct find_lib f = {0};
    if (g_lanes_patched)
        return;
    dl_iterate_phdr(find_lib_cb, &f);
    if (!f.base) {
        emit("status", "\"msg\":\"lanes: %s not loaded, nothing patched\"", NME_AA_LIB);
        return;
    }
    unsigned *mov1 = (unsigned *)(f.base + VERSION_MOV_1), *mov2 = (unsigned *)(f.base + VERSION_MOV_2);
    unsigned *disp = (unsigned *)(f.base + NAV_DISPATCH);
    void **slot = (void **)(f.base + NAV_DISPATCH_SLOT);
    if (*mov1 != VERSION_MOV_INSN || *mov2 != VERSION_MOV_INSN || disp[0] != 0xe5933004U ||
        disp[1] != 0xe3081004U || *slot != (void *)disp) {
        emit("status", "\"msg\":\"lanes: unexpected library build, nothing patched\"");
        return;
    }
    if (make_writable((unsigned long)slot, 0) != 0) {
        emit("status", "\"msg\":\"lanes: mprotect failed, nothing patched\"");
        return;
    }
    g_real_dispatch = (dispatch_fn)*slot;
    *slot = (void *)my_dispatch;
    g_lanes_patched = 1;
    route_patch(f.base);
    if (make_writable((unsigned long)mov1, 1) != 0 || make_writable((unsigned long)mov2, 1) != 0) {
        emit("status", "\"msg\":\"lanes: dispatch logged, version left at 1.5 (mprotect failed)\"");
        return;
    }
    *mov1 = (VERSION_MOV_INSN & ~0xffU) | LANES_MINOR;
    *mov2 = (VERSION_MOV_INSN & ~0xffU) | LANES_MINOR;
    __builtin___clear_cache((char *)mov1, (char *)(mov1 + 1));
    __builtin___clear_cache((char *)mov2, (char *)(mov2 + 1));
    emit("status", "\"msg\":\"lanes: version 1.%d\"", LANES_MINOR);
}

static int active(void)
{
    char comm[32] = {0};
    int fd, n;
    const char *s;

    if (g_active >= 0)
        return g_active;
    g_active = 0;
    fd = open("/proc/self/comm", O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return 0;
    n = read(fd, comm, sizeof comm - 1);
    close(fd);
    if (n <= 0 || strncmp(comm, SERVICE_COMM, strlen(SERVICE_COMM)) != 0)
        return 0;
    if (access(DISABLED_PATH, F_OK) == 0)
        return 0;
    s = getenv("NAC_AANAV_START");
    g_start_enabled = s && s[0] == '1';
    s = getenv("NAC_AANAV_IMAGE");
    g_image_enabled = s && s[0] == '1';
    s = getenv("NAC_AANAV_LANES");
    g_lanes_enabled = s && s[0] == '1';
    g_active = 1;
    return 1;
}

int CinemoCreateAndroidAuto(void **out)
{
    static create_fn real;
    void **vt;
    int rc;

    if (!real)
        real = (create_fn)dlsym(RTLD_NEXT, "CinemoCreateAndroidAuto");
    if (!real)
        return -1;
    rc = real(out);
    if (rc != 0 || !out || !*out || !active())
        return rc;

    vt = *(void ***)*out;
    if (!g_orig_vt) {
        memcpy(g_vt, vt - 2, sizeof g_vt);
        g_orig_vt = vt;
        g_real_setcb = (generic_fn)vt[VT_SETCALLBACKS];
        g_vt[2 + VT_SETCALLBACKS] = (void *)my_setcallbacks;
    }
    if (vt == g_orig_vt) {
        *(void ***)*out = &g_vt[2];
        g_aa = *out;
        emit("status", "\"msg\":\"hooked\",\"version\":\"%s\",\"start\":%d,\"image\":%d,\"lanes\":%d", VERSION,
             g_start_enabled, g_image_enabled, g_lanes_enabled);
        if (g_lanes_enabled)
            lanes_patch();
    } else {
        emit("status", "\"msg\":\"another vtable, not hooked\"");
    }
    return rc;
}

/* ---- turn pictures: the navigation configuration in Cinemo's metapool ------ */

/* ICinemoMetapool::SetValue as the service calls it for the navigation
 * configuration (CConfiguration::onSetNavigationConfiguration, FUN_00020b00):
 * (pool, name, 2, 0, 0, 0, &value, 4, 0), one call per value. The names are
 * 4-byte IDs Cinemo's libNmeSDK.so fills in at start-up. */
#define VT_POOL_SETVALUE (0x3c / 4)
#define IMAGE_SIZE 256
#define IMAGE_DEPTH 32
#define NAV_TYPE_IMAGE 1
typedef int (*setvalue_fn)(void *self, unsigned name, int type, int a, int b, int c, const void *data,
                           int len, int d);
static void **g_pool_orig_vt;
static void *g_pool_vt[2 + VT_COPY];
static setvalue_fn g_real_setvalue;

/* Our value for one of the navigation configuration names, or -1 for any other name */
static int nav_value(unsigned name)
{
    static const struct { const char *sym; int value; } keys[] = {
        {"CINEMO_METANAME_ANDROIDAUTO_NAVIGATION_TYPE", NAV_TYPE_IMAGE},
        {"CINEMO_METANAME_ANDROIDAUTO_NAVIGATION_WIDTH", IMAGE_SIZE},
        {"CINEMO_METANAME_ANDROIDAUTO_NAVIGATION_HEIGHT", IMAGE_SIZE},
        {"CINEMO_METANAME_ANDROIDAUTO_NAVIGATION_COLORDEPTH", IMAGE_DEPTH},
    };
    static const unsigned *ids[4];  /* looked up once; the IDs themselves read at each call */
    for (unsigned i = 0; i < sizeof keys / sizeof keys[0]; i++) {
        if (!ids[i])
            ids[i] = dlsym(RTLD_DEFAULT, keys[i].sym);
        if (ids[i] && *ids[i] && *ids[i] == name)
            return keys[i].value;
    }
    return -1;
}

static int my_setvalue(void *self, unsigned name, int type, int a, int b, int c, const void *data, int len,
                       int d)
{
    int mine;
    if (g_image_enabled && data && len == 4 && (mine = nav_value(name)) >= 0) {
        int theirs;
        memcpy(&theirs, data, 4);
        if (theirs != mine)
            emit("status", "\"msg\":\"navigation configuration\",\"name\":%u,\"from\":%d,\"to\":%d",
                 name, theirs, mine);
        return g_real_setvalue(self, name, type, a, b, c, &mine, len, d);
    }
    return g_real_setvalue(self, name, type, a, b, c, data, len, d);
}

int CinemoCreateMetapool(void **out)
{
    static create_fn real;
    void **vt;
    int rc;

    if (!real)
        real = (create_fn)dlsym(RTLD_NEXT, "CinemoCreateMetapool");
    if (!real)
        return -1;
    rc = real(out);
    if (rc != 0 || !out || !*out || !active() || !g_image_enabled)
        return rc;

    vt = *(void ***)*out;
    if (!g_pool_orig_vt) {
        memcpy(g_pool_vt, vt - 2, sizeof g_pool_vt);
        g_pool_orig_vt = vt;
        g_real_setvalue = (setvalue_fn)vt[VT_POOL_SETVALUE];
        g_pool_vt[2 + VT_POOL_SETVALUE] = (void *)my_setvalue;
    }
    if (vt == g_pool_orig_vt)
        *(void ***)*out = &g_pool_vt[2];
    else
        emit("status", "\"msg\":\"another metapool vtable, not hooked\"");
    return rc;
}
