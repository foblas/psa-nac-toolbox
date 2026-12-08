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
 *     (dropped when nobody listens) and appends it to /tmp/nac-aanav.log;
 *  4. with NAC_AANAV_START=1 in its environment, asks the phone to start the
 *     feed (ICinemoAndroidAutoNavigation::Start) after each navigation focus
 *     request, from a thread of its own, since the service never does;
 *  5. with NAC_AANAV_IMAGE=1, asks the phone for its turn pictures: it wraps
 *     CinemoCreateMetapool and, where the service stores the HMI's navigation
 *     configuration in the pool (SetValue, slot +0x3c; type 2 "enum", no
 *     size), passes on type 1 "image", IMAGE_SIZE x IMAGE_SIZE, 32 bits. The
 *     phone reads it at its next connect and then sends a PNG with every turn
 *     (the enums too); the latest is kept in IMAGE_PATH.
 *  6. with NAC_AANAV_TOUCH=<num>/<den> (e.g. 3/2), scales the touch
 *     coordinates the service gets from its Wayland surface: it wraps
 *     wl_proxy_add_listener and, for the wl_touch listener the service itself
 *     registers, multiplies x and y of "down" and "motion" by num/den. For
 *     Android Auto across the whole screen (AA_FULLSCREEN.md): the service
 *     still treats its surface as 1280x720 and passes touches to the phone
 *     unscaled, while the picture is 1920 wide.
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
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#ifndef VERSION
#define VERSION "dev"
#endif

#define SOCK_PATH "/tmp/nac-aanav.sock"
#define LOG_PATH "/tmp/nac-aanav.log"
#define LOG_MAX (1024 * 1024)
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
static int g_sock = -1;
static long g_logged;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;

/* ---- output ------------------------------------------------------------ */

static void out_raw(const char *line, int n)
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
    if (g_logged < LOG_MAX) {
        fd = open(LOG_PATH, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
        if (fd >= 0) {
            if (write(fd, line, n) == n)
                g_logged += n;
            if (write(fd, "\n", 1) == 1)
                g_logged++;
            close(fd);
        }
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
    out_raw(line, n);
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

/* NAC_AANAV_TOUCH: "<num>/<den>", both 1..16; anything else leaves touches alone.
 * Applied as a float (VFP): an integer division would pull libgcc's
 * division-by-zero handler, which needs raise() from libc. */
static int g_touch_num, g_touch_den;
static float g_touch_factor;

static int small_int(const char **p)
{
    int v = 0, n = 0;
    while (**p >= '0' && **p <= '9' && n < 3) {
        v = v * 10 + (**p - '0');
        (*p)++;
        n++;
    }
    return n ? v : -1;
}

static void parse_touch_scale(const char *s)
{
    int num, den;
    if (!s || !*s)
        return;
    num = small_int(&s);
    if (*s++ != '/')
        return;
    den = small_int(&s);
    if (*s || num < 1 || num > 16 || den < 1 || den > 16 || num == den)
        return;
    g_touch_num = num;
    g_touch_den = den;
    g_touch_factor = (float)num / (float)den;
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
        if (t[CB_FOCUS] && t[CB_FOCUS] != (void *)on_focus) {
            g_orig_focus = (focus_fn)t[CB_FOCUS];
            t[CB_FOCUS] = (void *)on_focus;
        }
        emit("status", "\"msg\":\"SetCallbacks\",\"filled\":%d,\"start\":%d", filled, g_start_enabled);
    }
    return g_real_setcb(self, a1, table, c);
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
    parse_touch_scale(getenv("NAC_AANAV_TOUCH"));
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
        emit("status", "\"msg\":\"hooked\",\"version\":\"%s\",\"start\":%d,\"image\":%d,\"touch\":\"%d/%d\"",
             VERSION, g_start_enabled, g_image_enabled, g_touch_num, g_touch_den);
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

/* ---- touch: scaling the service's wl_touch events ------------------------ */

/* libwayland-client: a proxy starts with its wl_object, whose first word is the
 * interface; struct wl_interface is {name, version, method_count, methods,
 * event_count, events}. wl_touch events: 0 down(data, touch, serial, time,
 * surface, id, x, y), 1 up, 2 motion(data, touch, time, id, x, y), 3 frame,
 * 4 cancel, then more in newer versions. x and y are wl_fixed_t (24.8). */
#define TOUCH_EV_DOWN 0
#define TOUCH_EV_MOTION 2
#define TOUCH_EV_MAX 8
#define TOUCH_SLOTS 4

typedef void (*wl_fn)(void);
typedef int (*add_listener_fn)(void *proxy, const wl_fn *impl, void *data);
typedef void (*down_fn)(void *data, void *touch, unsigned serial, unsigned time, void *surface, int id, int x,
                        int y);
typedef void (*motion_fn)(void *data, void *touch, unsigned time, int id, int x, int y);

static struct {
    void *proxy;
    const wl_fn *orig;
    wl_fn mine[TOUCH_EV_MAX];
} g_touch[TOUCH_SLOTS];

static const wl_fn *touch_orig(void *proxy)
{
    for (int i = 0; i < TOUCH_SLOTS; i++)
        if (g_touch[i].proxy == proxy)
            return g_touch[i].orig;
    return NULL;
}

static int touch_scale(int v)
{
    return (int)((float)v * g_touch_factor); /* wl_fixed_t (24.8): exact enough in a float */
}

static void my_touch_down(void *data, void *touch, unsigned serial, unsigned time, void *surface, int id, int x,
                          int y)
{
    const wl_fn *o = touch_orig(touch);
    if (o && o[TOUCH_EV_DOWN])
        ((down_fn)o[TOUCH_EV_DOWN])(data, touch, serial, time, surface, id, touch_scale(x), touch_scale(y));
}

static void my_touch_motion(void *data, void *touch, unsigned time, int id, int x, int y)
{
    const wl_fn *o = touch_orig(touch);
    if (o && o[TOUCH_EV_MOTION])
        ((motion_fn)o[TOUCH_EV_MOTION])(data, touch, time, id, touch_scale(x), touch_scale(y));
}

int wl_proxy_add_listener(void *proxy, const wl_fn *impl, void *data)
{
    static add_listener_fn real;
    static const void *touch_iface;
    const void *iface;
    int events, slot;

    if (!real)
        real = (add_listener_fn)dlsym(RTLD_NEXT, "wl_proxy_add_listener");
    if (!real)
        return -1;
    /* Only the service's own wl_touch listener, when a scale is set */
    if (!proxy || !impl || !in_service_text(__builtin_return_address(0)) || !active() || !g_touch_num)
        return real(proxy, impl, data);
    if (!touch_iface)
        touch_iface = dlsym(RTLD_DEFAULT, "wl_touch_interface");
    iface = *(const void *const *)proxy;
    if (!touch_iface || iface != touch_iface)
        return real(proxy, impl, data);

    events = ((const int *)iface)[4];
    if (events < TOUCH_EV_MOTION + 1 || events > TOUCH_EV_MAX) {
        emit("status", "\"msg\":\"touch: unexpected wl_touch (%d events), left alone\"", events);
        return real(proxy, impl, data);
    }
    pthread_mutex_lock(&g_lock);
    for (slot = 0; slot < TOUCH_SLOTS && g_touch[slot].proxy && g_touch[slot].proxy != proxy; slot++)
        ;
    if (slot == TOUCH_SLOTS) {
        pthread_mutex_unlock(&g_lock);
        emit("status", "\"msg\":\"touch: no free slot, left alone\"");
        return real(proxy, impl, data);
    }
    for (int i = 0; i < TOUCH_EV_MAX; i++)
        g_touch[slot].mine[i] = i < events ? impl[i] : NULL;
    g_touch[slot].mine[TOUCH_EV_DOWN] = (wl_fn)my_touch_down;
    g_touch[slot].mine[TOUCH_EV_MOTION] = (wl_fn)my_touch_motion;
    g_touch[slot].orig = impl;
    g_touch[slot].proxy = proxy;
    pthread_mutex_unlock(&g_lock);
    emit("status", "\"msg\":\"touch scaled\",\"num\":%d,\"den\":%d,\"events\":%d", g_touch_num, g_touch_den,
         events);
    return real(proxy, g_touch[slot].mine, data);
}
