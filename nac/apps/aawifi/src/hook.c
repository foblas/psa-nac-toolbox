/* libnac-aawifi.so: wireless Android Auto research (AA_WIRELESS.md).
 *
 * An LD_PRELOAD hook for the NAC's Android Auto service
 * (conn_AndroidAutoProjection.out), next to libnac-aanav.so. Cinemo's
 * Android Auto stack (libNmeAndroidAuto.so v1.5) talks to the phone only
 * through two functions it imports from libNmeBaseClasses.so:
 *
 *   NmeClassFactory::CreateUSBLib(INmeUSBLib**)       its USB library object
 *   NmeUSBLibAOAP::LaunchAOA(lib, path, ..., IfaceInfo&, NmeUSBAutoDeviceHandle&)
 *       switches the phone at path to accessory mode, opens it, returns the
 *       interface and endpoints and a device handle {lib, handle}
 *
 * and then reads and writes with the library's bulk transfer: vtable +0x70
 * (lib, handle, endpoint, buffer, length, int *transferred, timeout ms) for
 * its writes, +0x74 (the same, timeout -1) for its reader thread; 0 = done,
 * -7 = timeout, other negatives = errors.
 *
 * This hook:
 *   - listens on TCP AAWIFI_PORT (default 5288) inside the service and keeps
 *     the newest connection (the phone, after the Wi-Fi handshake);
 *   - replaces LaunchAOA: for a device path containing AAWIFI_PATH (default
 *     "/dev/bus/usb/999/"), it skips USB, waits up to 20 s for that
 *     connection, and returns interface 0, endpoints 0x81 (in) / 0x01 (out)
 *     and a marker handle; any other path goes to the real LaunchAOA, so
 *     wired Android Auto is untouched;
 *   - wraps the USB library's vtable slots 0x3c..0xa0: calls with the marker
 *     handle are answered here (bulk transfers on the socket, anything else
 *     "done"), every real handle goes to the original function.
 *
 * Active only when the environment has AAWIFI_PORT (set by the systemd
 * drop-in that preloads it). Logs to /tmp/nac-aawifi-hook.log. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define LOG_FILE "/tmp/nac-aawifi-hook.log"
#define SESSION_FILE "/tmp/nac-aawifi.session"   /* "1" while a wireless session runs, else "0" (for nac-aawifi daemon) */
#define FIRST_SLOT (0x3c / 4)
#define LAST_SLOT (0xa0 / 4)
#define BULK_SLOT (0x70 / 4)      /* bulk transfer with a timeout (the transport's write) */
#define READ_SLOT (0x74 / 4)      /* the same without one (timeout -1: its reader thread) */
#define CLOSE_SLOT (0x3c / 4)

static char marker_object;
#define MARKER ((void *)&marker_object)

static int active;
static const char *fake_path = "/dev/bus/usb/999/";
static int listen_port = 5288;

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int phone_fd = -1;       /* the newest connection, not yet taken */
static int session_fd = -1;     /* the one the session uses */

typedef int (*slot_fn)(void *, void *, int, int, int, int, int, int);
static slot_fn original[LAST_SLOT + 1];
static void **patched_vtable;

/* ---- log ------------------------------------------------------------------ */

static void logf_(const char *fmt, ...)
{
    char line[512];
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    int n = snprintf(line, sizeof line, "%ld.%03ld ", (long)ts.tv_sec, ts.tv_nsec / 1000000);
    va_list ap;
    va_start(ap, fmt);
    n += vsnprintf(line + n, sizeof line - (size_t)n, fmt, ap);
    va_end(ap);
    if (n > (int)sizeof line - 2)
        n = (int)sizeof line - 2;
    line[n++] = '\n';
    int fd = open(LOG_FILE, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0 && lseek(fd, 0, SEEK_END) > 512 * 1024) {  /* runs for good: keep it small */
        close(fd);
        fd = open(LOG_FILE, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    }
    if (fd >= 0) {
        if (write(fd, line, (size_t)n) < 0) {}
        close(fd);
    }
}

static void session_state(int on)
{
    int fd = open(SESSION_FILE ".new", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0)
        return;
    if (write(fd, on ? "1\n" : "0\n", 2) < 0) {}
    close(fd);
    rename(SESSION_FILE ".new", SESSION_FILE);
}

/* ---- the TCP side ------------------------------------------------------------ */

/* A phone that leaves the Wi-Fi (out of range, or the user drops the hotspot)
 * usually sends no TCP FIN, so the socket stays half-open: the reader thread
 * blocks in poll() with no timeout and never returns, the device is never
 * released, and Android Auto freezes on its last frame with the hotspot stuck
 * on. Keepalive makes the kernel probe an idle peer and drop a dead one, so
 * recv() returns an error, bulk() reports -4, and the stack tears the session
 * down by itself. A live but quiet phone answers the probes (a bare ACK, below
 * the app), so an ordinary pause in the stream is safe. ~2 s idle + 3 probes
 * 1 s apart tears a vanished phone down in about 5 s. */
static void keepalive(int fd)
{
    int on = 1, idle = 2, intvl = 1, cnt = 3, usertmo = 6000;
    setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof on);
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof idle);
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof intvl);
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof cnt);
    setsockopt(fd, IPPROTO_TCP, TCP_USER_TIMEOUT, &usertmo, sizeof usertmo);  /* bounds unacked writes too */
}

static void *listener(void *arg)
{
    (void)arg;
    int s = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons((unsigned short)listen_port);
    if (s < 0 || bind(s, (struct sockaddr *)&a, sizeof a) < 0 || listen(s, 4) < 0) {
        logf_("listen on %d failed (errno %d)", listen_port, errno);
        return NULL;
    }
    logf_("listening on TCP %d", listen_port);
    for (;;) {
        struct sockaddr_in peer;
        socklen_t pl = sizeof peer;
        int c = accept(s, (struct sockaddr *)&peer, &pl);
        if (c < 0) {
            usleep(100000);
            continue;
        }
        unsigned char *ip = (unsigned char *)&peer.sin_addr.s_addr;
        setsockopt(c, IPPROTO_TCP, 1 /* TCP_NODELAY */, &one, sizeof one);
        keepalive(c);
        pthread_mutex_lock(&lock);
        int old = phone_fd;
        phone_fd = c;
        pthread_mutex_unlock(&lock);
        if (old >= 0)
            close(old);
        logf_("phone connected from %u.%u.%u.%u:%u (fd %d)", ip[0], ip[1], ip[2], ip[3], ntohs(peer.sin_port), c);
    }
    return NULL;
}

/* ---- the USB library's vtable ------------------------------------------------- */

static unsigned long long bytes_in, bytes_out;
static volatile int reading;            /* a read is waiting in poll/recv */
static volatile long last_read_ms;      /* when the last read returned */

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

/* Once a second while a session runs: is a read pending, and how much is
 * waiting unread in the socket? (Tells a quiet phone from a stuck reader.) */
static void *watchdog(void *arg)
{
    (void)arg;
    for (;;) {
        sleep(1);
        int fd = session_fd;
        if (fd < 0)
            continue;
        int queued = -1;
        ioctl(fd, FIONREAD, &queued);
        long idle = now_ms() - last_read_ms;
        if (idle > 700 || queued > 32768)
            logf_("watchdog: read %s, last read returned %ld ms ago, %d bytes unread in the socket",
                  reading ? "pending" : "NOT pending", idle, queued);
    }
    return NULL;
}
static int shown_in, shown_out;

static void show(const char *dir, const unsigned char *b, int n, int *shown)
{
    if (*shown >= 4)  /* the start of each session (version exchange, TLS) */
        return;
    (*shown)++;
    char hex[3 * 16 + 1];
    int k = n < 16 ? n : 16;
    for (int i = 0; i < k; i++)
        snprintf(hex + 3 * i, 4, "%02x ", b[i]);
    hex[3 * k] = 0;
    logf_("%s %d bytes: %s%s", dir, n, hex, n > 16 ? "..." : "");
}

static int bulk(int endpoint, unsigned char *buf, int len, int *transferred, int timeout_ms)
{
    int fd = session_fd;
    if (transferred)
        *transferred = 0;
    if (fd < 0)
        return -4; /* no device */
    if (endpoint & 0x80) {
        struct pollfd p = {.fd = fd, .events = POLLIN};
        reading = 1;
        int r = poll(&p, 1, timeout_ms > 0 ? timeout_ms : -1);
        reading = 0;
        last_read_ms = now_ms();
        if (r == 0)
            return -7; /* timeout */
        if (r < 0)
            return errno == EINTR ? -7 : -1;
        ssize_t n = recv(fd, buf, (size_t)len, 0);
        if (n <= 0) {
            logf_("read: connection closed (%d, errno %d)", (int)n, errno);
            return -4;
        }
        if (transferred)
            *transferred = (int)n;
        bytes_in += (unsigned long long)n;
        show("phone ->", buf, (int)n, &shown_in);
        return 0;
    }
    int done = 0;
    while (done < len) {
        ssize_t n = send(fd, buf + done, (size_t)(len - done), MSG_NOSIGNAL);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            logf_("write: failed (errno %d)", errno);
            return -4;
        }
        done += (int)n;
    }
    if (transferred)
        *transferred = done;
    bytes_out += (unsigned long long)done;
    show("-> phone", buf, done, &shown_out);
    return 0;
}

static int fake_call(int slot, int a, int b, int c, int d, int e, int f)
{
    if (slot == BULK_SLOT || slot == READ_SLOT)
        return bulk(a, (unsigned char *)b, c, (int *)d, e);
    if (slot == CLOSE_SLOT) {
        int fd = session_fd;
        session_fd = -1;
        if (fd >= 0)
            close(fd);
        logf_("session closed (device handle released): %llu bytes from the phone, %llu to it", bytes_in, bytes_out);
        session_state(0);
        return 0;
    }
    logf_("slot 0x%x on the marker handle (%x %x %x %x %x %x): done", slot * 4, a, b, c, d, e, f);
    return 0;
}

#define THUNK(n)                                                                              \
    static int thunk_##n(void *lib, void *h, int a, int b, int c, int d, int e, int f)       \
    {                                                                                         \
        if (h == MARKER)                                                                      \
            return fake_call(n, a, b, c, d, e, f);                                               \
        return original[n](lib, h, a, b, c, d, e, f);                                         \
    }
THUNK(15) THUNK(16) THUNK(17) THUNK(18) THUNK(19) THUNK(20) THUNK(21) THUNK(22) THUNK(23)
THUNK(24) THUNK(25) THUNK(26) THUNK(27) THUNK(28) THUNK(29) THUNK(30) THUNK(31) THUNK(32)
THUNK(33) THUNK(34) THUNK(35) THUNK(36) THUNK(37) THUNK(38) THUNK(39) THUNK(40)
static slot_fn thunks[LAST_SLOT + 1] = {
    [15] = thunk_15, [16] = thunk_16, [17] = thunk_17, [18] = thunk_18, [19] = thunk_19,
    [20] = thunk_20, [21] = thunk_21, [22] = thunk_22, [23] = thunk_23, [24] = thunk_24,
    [25] = thunk_25, [26] = thunk_26, [27] = thunk_27, [28] = thunk_28, [29] = thunk_29,
    [30] = thunk_30, [31] = thunk_31, [32] = thunk_32, [33] = thunk_33, [34] = thunk_34,
    [35] = thunk_35, [36] = thunk_36, [37] = thunk_37, [38] = thunk_38, [39] = thunk_39,
    [40] = thunk_40,
};

static int patch_vtable(void *lib)
{
    void **vt = *(void ***)lib;
    if (vt == patched_vtable)
        return 0;
    if (patched_vtable) {
        logf_("a second USB library vtable %p (patched %p): not patched", (void *)vt, (void *)patched_vtable);
        return -1;
    }
    long page = sysconf(_SC_PAGESIZE);
    unsigned long start = (unsigned long)&vt[FIRST_SLOT] & ~(unsigned long)(page - 1);
    unsigned long end = (unsigned long)&vt[LAST_SLOT + 1];
    if (mprotect((void *)start, end - start, PROT_READ | PROT_WRITE) < 0) {
        logf_("mprotect failed (errno %d)", errno);
        return -1;
    }
    for (int i = FIRST_SLOT; i <= LAST_SLOT; i++) {
        original[i] = (slot_fn)vt[i];
        vt[i] = (void *)thunks[i];
    }
    mprotect((void *)start, end - start, PROT_READ);
    patched_vtable = vt;
    logf_("USB library vtable %p: slots 0x%x-0x%x wrapped", (void *)vt, FIRST_SLOT * 4, LAST_SLOT * 4);
    return 0;
}

/* ---- LaunchAOA ------------------------------------------------------------------ */

/* A waiting connection can be one the phone gave up on: it connects about 2 s
 * after joining the hotspot and closes after about 20 s without a session. If
 * a try ends before its LaunchAOA (bench 2026-12-09: the hotspot went away
 * mid-try), that connection waits for the next try, which gets it after the
 * phone closed it ("read: connection closed (0, errno 0)") while the new one
 * waits for the try after, and so on: no session ever starts. A live phone
 * sends nothing before the NAC does, so a peek finds no data (EAGAIN); a
 * closed one reads 0 (end of stream) or an error. */
static int connection_alive(int fd)
{
    char b;
    ssize_t n = recv(fd, &b, 1, MSG_PEEK | MSG_DONTWAIT);
    return n > 0 || (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK));
}

typedef int (*launch_fn)(void *, void *, void *, void *, int, int, void *, void *, void *);
#define LAUNCH_AOA "_ZN13NmeUSBLibAOAP9LaunchAOAEP10INmeUSBLibRK9NmeStringRKNS_13AccessoryInfoEP23INmeUSBLibAOAPCallbacksiiRS2_RNS_9IfaceInfoER22NmeUSBAutoDeviceHandle"

int _ZN13NmeUSBLibAOAP9LaunchAOAEP10INmeUSBLibRK9NmeStringRKNS_13AccessoryInfoEP23INmeUSBLibAOAPCallbacksiiRS2_RNS_9IfaceInfoER22NmeUSBAutoDeviceHandle(
    void *lib, void *path, void *info, void *callbacks, int a, int b, void *out_path, void *iface, void *handle)
{
    static launch_fn real;
    if (!real)
        real = (launch_fn)dlsym(RTLD_NEXT, LAUNCH_AOA);
    const char *p = path ? *(const char **)path : NULL; /* NmeString: its first word is the text */
    if (!active || !p || !strstr(p, fake_path)) {
        if (active)
            logf_("LaunchAOA(%s): a real device, passed on", p ? p : "(null)");
        return real ? real(lib, path, info, callbacks, a, b, out_path, iface, handle) : -1;
    }
    logf_("LaunchAOA(%s): wireless, waiting for the phone's TCP connection", p);
    if (patch_vtable(lib) < 0)
        return -1;
    int fd = -1;
    for (int i = 0; i < 200 && fd < 0; i++) {
        pthread_mutex_lock(&lock);
        fd = phone_fd;
        phone_fd = -1;
        pthread_mutex_unlock(&lock);
        if (fd >= 0 && !connection_alive(fd)) {
            logf_("LaunchAOA: fd %d is a connection the phone already closed (an earlier try's): dropped", fd);
            close(fd);
            fd = -1;
        }
        if (fd < 0)
            usleep(100000);
    }
    if (fd < 0) {
        logf_("LaunchAOA: no phone connection within 20 s");
        return -1;
    }
    if (session_fd >= 0)
        close(session_fd);
    session_fd = fd;
    bytes_in = bytes_out = 0;
    shown_in = shown_out = 0;
    unsigned char *ii = iface;
    memset(ii, 0, 10);
    ii[1] = 0;     /* interface */
    ii[2] = 0x81;  /* bulk in (the transport keeps it at +0x5c) */
    ii[6] = 0x01;  /* bulk out (+0x5d, used by its write) */
    void **h = handle;
    h[0] = lib;
    h[1] = MARKER;
    logf_("LaunchAOA: session on fd %d", fd);
    session_state(1);
    return 0;
}

/* ---- start ------------------------------------------------------------------------ */

__attribute__((constructor)) static void start(void)
{
    const char *port = getenv("AAWIFI_PORT");
    if (!port)
        return;
    /* only in the service itself: its children inherit LD_PRELOAD too */
    char comm[32] = "";
    int cf = open("/proc/self/comm", O_RDONLY);
    if (cf >= 0) {
        ssize_t n = read(cf, comm, sizeof comm - 1);
        close(cf);
        comm[n > 0 ? n : 0] = 0;
    }
    if (strncmp(comm, "conn_AndroidAut", 15) != 0)
        return;
    listen_port = 0;
    for (const char *c = port; *c >= '0' && *c <= '9'; c++)
        listen_port = listen_port * 10 + (*c - '0');  /* not atoi: the build's headers map it to a newer glibc */
    const char *path = getenv("AAWIFI_PATH");
    if (path && *path)
        fake_path = path;
    active = 1;
    session_state(0);
    logf_("libnac-aawifi loaded (port %d, wireless path %s)", listen_port, fake_path);
    pthread_attr_t attr;
    pthread_t t;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    if (pthread_create(&t, &attr, listener, NULL) != 0)
        logf_("no listener thread");
    if (pthread_create(&t, &attr, watchdog, NULL) != 0)
        logf_("no watchdog thread");
    pthread_attr_destroy(&attr);
}
