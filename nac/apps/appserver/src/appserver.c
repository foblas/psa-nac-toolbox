/*
 * nac-appserver: serves the bridge's web app to the NAC browser from a local
 * copy, speaking the bridge's own WebSocket protocol (step 1 of the NAC app
 * service, see WEBAPP_ROADMAP.md). Loader v4 in the browser tries
 * ws://127.0.0.1:18300 first and falls back to the bridge.
 *
 *   ws://127.0.0.1:18300/                         the startup socket: sends
 *       bootloader.js as one text message, then closes (1000). Without a
 *       complete local copy it closes at once (1011), so the loader moves on
 *       to the bridge.
 *   /?resource=app-bundle&transfer=chunks-v1[&offset=N&bundleId=ID]
 *       transfer metadata, then the app envelope in text messages of at most
 *       8192 bytes, then close (1000). Resumes at N when ID matches.
 *   /?resource=app-bundle                         the envelope as one message.
 *   /?api=1                                       one request, one reply: passed to
 *       the bridge (step 3, api_call()); {"ok":false,"error":"bridge-offline"}
 *       when it can't be reached. Then the web app decodes the NAC's own CAN
 *       frames itself: GET canframes.json is always answered by the NAC, with
 *       its CAN frames as they are (frames.h; the AEE2010 table and decoder
 *       are in can_table/). GET navigation.json is the NAC's own too: Android
 *       Auto's turn-by-turn from the hook in the Android Auto service (nav.h),
 *       and GET navturn.json the phone's picture of the next turn (base64 PNG).
 *       GET media.json: the source playing and Android Auto's track (media.h);
 *       GET mediaart.json its cover (base64 PNG).
 *       GET and POST settings.json: the custom apps' settings, for the NAC
 *       settings page (settings.h). GET and POST logs.json: the USB drives, and
 *       copying the apps' logs to one (logcopy.h). GET nacpage.json: {"title","api","size",
 *       "id"} when that page (NAC_PAGE under -C) is there, else an error.
 *   /?nacpage=1[&offset=N&bundleId=ID]            the NAC settings page as
 *       chunks-v1 (metadata with "id":"nac-page", then text messages), resumed
 *       at N when ID matches; {"ok":false,...} when there is none.
 *   /ws                                          relayed to the bridge frame by
 *       frame (Telecoding; relay()); a 1011 close when it can't be reached.
 *   /?refresh=1                                   checks the bridge now;
 *       answers {"ok":true}. With &wait=1 it answers once that check has run (at
 *       most REFRESH_WAIT_MS): {"ok":true,"result":"<the check's log line>",
 *       "copy":"<bundle ID of the copy now>","served":"<bundle ID last served>"},
 *       so the app's Reload gets the bridge's newest app (fetched by then), and
 *       the running app (the bundle last served: one browser on the NAC) can
 *       tell that a newer one has arrived since it was loaded.
 *   /?status=1                                    {"ok":true,"copy":"<ID>","served":"<ID>"}
 *       at once, without checking the bridge: the app asks it now and then to
 *       see whether the service's own checks have fetched a newer app.
 *
 * The local copy is in the www folder (-w):
 *   bootloader.js     the bridge's bootloader, unchanged
 *   app-bundle.json   the app envelope {"ok":true,"id":"app-bundle",...}, ASCII
 * The bundle ID is the first 32 hex digits of SHA-256 of app-bundle.json, the
 * same as the bridge's. Files are read for every request, so a new copy is
 * served as soon as it is in place.
 *
 * The service keeps the copy itself (step 2): at start, every -i seconds and
 * on /?refresh=1 or SIGUSR1 it reads the NAC's start page with nac-urlpsa (-u).
 * When that names a bridge (loader mode or the Direct page), it downloads the
 * app from there if the bundle ID differs (fetch.c). The address is never
 * stored: whoever changes the setup rewrites the start page, and the service
 * follows it. A factory start page means no bridge: nothing is fetched.
 *
 * Car data (step 4): the service is the one reader of /dev/vuc_spy (-s; spy.c),
 * keeps its CAN frames for GET canframes.json (frames.c) and passes every copy
 * on to nac-vucspy on SPY_SOCKET. Turn-by-turn (nav.c): it is the one reader of
 * NAV_SOCKET, where libnac-aanav.so in the Android Auto service sends each turn
 * and distance, and keeps the latest for GET navigation.json. It decodes
 * nothing itself: a decoding fix goes into the web app, not into this program.
 *
 * Only connections whose Origin is "null" (the data: start page) or "file://"
 * (a page on the NAC itself, e.g. share/appserver/nac-page.html) are accepted,
 * unless -o is given (tests).
 *
 * Phones (-W port, on all addresses; 60-appserver.sh opens it in the firewall on
 * the Wi-Fi client interface only, the bridge's network): GET / is the launcher
 * share/appserver/nac-page.html, which loads the NAC settings page over WebSocket
 * from the same address (?nacpage=1) and the page talks to ?api=1 there. Nothing
 * else is served on that port, and WebSockets only with the Origin
 * http://<the Host header>, and GET /logs.zip, the logs a copy to USB would have
 * (logcopy.h), and POST /update/<file>, an update for the USB updater to install
 * (upload.h). All of it only while PHONE=1 in etc/appserver.conf
 * (App service's switch on the page, read for every connection); otherwise / is
 * a short page that says how to switch it on. The bridge's http://<bridge>/nac
 * sends phones here: it knows the NAC's address from this service's connections,
 * which say "User-Agent: nac-appserver" (fetch.c).
 *
 * Usage: nac-appserver [-l address] [-P port] [-w www] [-p pidfile] [-u nac-urlpsa]
 *                      [-i seconds] [-B host[:port]] [-s spy-device] [-S spy-socket]
 *                      [-A nav-socket] [-T turn-picture] [-K settings] [-y sink] [-E auto|bench|bluetooth-address] [-D port]
 *                      [-C custom-dir] [-L root] [-W port] [-M] [-n] [-c] [-o] [-v] [-V]
 *   -C  the custom folder whose apps' settings settings.json shows and changes
 *       (default SETTINGS_CUSTOM, /Data/mnt-wt/custom)
 *   -L  the folder logs.json takes for / (logcopy.h; tests)
 *   -D  also listen on all addresses at this port for PC tools: /ws speaks the bridge's
 *       diagnostic protocol over the ELM327 (PyPSADiag's Websocket mode; needs -E)
 *   -W  also listen on all addresses at this port for phones: the NAC settings page
 *       (see above)
 *   -s  the spy device (default /dev/vuc_spy; "" = no car data)
 *   -S  the socket nac-vucspy reads the copies from (default SPY_SOCKET)
 *   -A  the socket the Android Auto hook sends turns to (default NAV_SOCKET; "" = none)
 *   -T  the hook's turn picture, for GET navturn.json (default NAV_IMAGE)
 *   -m  check a speed limit map, print its region and date, and exit (for the
 *       updater; speedlimit.h)
 *   -M  no media listener: GET media.json then knows nothing (tests)
 *   -K  the settings file whose CLUSTER=1 shows the turns on the car's displays
 *       (default CLUSTER_CONF; "" = never; cluster.h)
 *   -y  write those setSignals calls to this file instead of sending them (tests)
 *   -n  never download the app: serve the copy in www as it is (testing a
 *       local build); the start page still names the bridge to relay to
 *   -i  seconds between checks (default 300; 0: only at start and on request)
 *   -B  use this bridge instead of reading the start page (tests)
 *   -c  check once, print the result and exit (no server)
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <net/if.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include "frames.h"
#include "nav.h"
#include "navmute.h"
#include "speedlimit.h"
#include "media.h"
#include "settings.h"
#include "dltlog.h"
#include "logcopy.h"
#include "upload.h"
#include "cluster.h"
#include "sigmap.h"
#include "elm327_api.h"
#include "elm327_psa.h"
#include "elm327_link.h"
#include "fetch.h"
#include "hash.h"
#include "spy.h"

#ifndef VERSION
#define VERSION "dev"
#endif

#define DEFAULT_ADDRESS "127.0.0.1"
#define DEFAULT_PORT 18300
#define DEFAULT_WWW "/Data/mnt-wt/custom/www"
#define DEFAULT_PIDFILE "/tmp/nac-appserver.pid"
#define DEFAULT_URLPSA "/Data/mnt-wt/custom/bin/nac-urlpsa"
#define DEFAULT_INTERVAL 300
#define RETRY_FIRST 15
#define RELAY_CONNECT_MS 2000        /* an unreachable bridge is answered quickly */
#define BRIDGE_DOWN_MS 4000          /* after a failed connect: bridge-offline at once for this long */
#define RELAY_API_IDLE_MS 30000      /* an API call's reply */
#define RELAY_IDLE_MS (60 * 60 * 1000) /* an open Telecoding session */
#define MAX_RELAY_FRAME (4 * 1024 * 1024)
#define DBUS_ENV "DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket"
#define CHUNK 8192
#define MAX_CLIENTS 16
#define MAX_REQUEST 4096
#define MAX_API_MESSAGE 16384
#define MAX_FILE (16 * 1024 * 1024)
#define WS_GUID "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

static const char *www = DEFAULT_WWW;
static const char *urlpsa = DEFAULT_URLPSA;
static const char *bridge_override;
static const char *elm327_address;
static int elm327_enabled;
static int elm327_bench;
/* -D: the ELM327 for PC tools (PyPSADiag's Websocket mode) at ws://<NAC>:<port>/ws. */
static int psa_port;
static int phone_port;  /* -W: the NAC page for phones on the bridge's Wi-Fi */
static pthread_mutex_t elm327_write_lock = PTHREAD_MUTEX_INITIALIZER;
static volatile sig_atomic_t stop;
static const char *spy_path = "/dev/vuc_spy";
static const char *spy_socket = SPY_SOCKET;
static const char *nav_socket = NAV_SOCKET;
static const char *nav_image = NAV_IMAGE;
static int media_off;
static const char *cluster_conf = CLUSTER_CONF;
static const char *cluster_sink = NULL;
static int interval = DEFAULT_INTERVAL;
static int no_download;  /* -n: serve the copy in www as it is (bench tests of a local build) */
static volatile sig_atomic_t refresh_requested;

/* Checks started and finished, and the last one's result line, for /?refresh=1&wait=1. */
#define REFRESH_WAIT_MS 60000
static pthread_mutex_t check_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t check_done = PTHREAD_COND_INITIALIZER;
static unsigned long checks_started, checks_finished;
static char check_result[400];
static char served_id[33];  /* the bundle last served in full: the app the NAC browser runs */
static void put(char *dst, size_t cap, const char *src);
static int any_origin;
static int verbose;
static int clients;
static pthread_mutex_t clients_lock = PTHREAD_MUTEX_INITIALIZER;

static void say(const char *fmt, ...)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    char line[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    fprintf(stderr, "[%ld.%03ld] %s\n", (long)ts.tv_sec, ts.tv_nsec / 1000000, line);
}

#define debug(...) do { if (verbose) say(__VA_ARGS__); } while (0)

/* --- files -------------------------------------------------------------------- */

/* The whole file, or NULL when it is missing, empty or too big. */
static char *load_path(const char *path, size_t *size)
{
    FILE *f = fopen(path, "rb");
    if (!f)
        return NULL;
    char *data = NULL;
    struct stat st;
    if (fstat(fileno(f), &st) == 0 && st.st_size > 0 && st.st_size <= MAX_FILE) {
        data = malloc((size_t)st.st_size);
        if (data && fread(data, 1, (size_t)st.st_size, f) != (size_t)st.st_size) {
            free(data);
            data = NULL;
        }
        *size = (size_t)st.st_size;
    }
    fclose(f);
    return data;
}

/* A file of the www folder */
static char *load(const char *name, size_t *size)
{
    char path[512];
    snprintf(path, sizeof path, "%s/%s", www, name);
    return load_path(path, size);
}

/* The NAC settings page (CUSTOM/share/appserver/nac-page.js) and its ID (the
 * first 32 hex digits of its SHA-256, like a bundle ID); NULL when there is none. */
static char *load_page(size_t *size, char id[33])
{
    char path[512];
    snprintf(path, sizeof path, "%s/%s", settings_dir(), NAC_PAGE);
    char *page = load_path(path, size);
    if (page) {
        uint8_t digest[32];
        sha256(page, *size, digest);
        hex(digest, 16, id);
    }
    return page;
}

struct copy {
    char *bootloader, *bundle;
    size_t bootloader_size, bundle_size;
    char id[33];
};

/* Both files, or nothing: a bootloader without its bundle would only fail later. */
static int load_copy(struct copy *c)
{
    memset(c, 0, sizeof *c);
    c->bootloader = load("bootloader.js", &c->bootloader_size);
    c->bundle = load("app-bundle.json", &c->bundle_size);
    if (!c->bootloader || !c->bundle) {
        free(c->bootloader);
        free(c->bundle);
        memset(c, 0, sizeof *c);
        return 0;
    }
    uint8_t digest[32];
    sha256(c->bundle, c->bundle_size, digest);
    hex(digest, 16, c->id);
    return 1;
}

static void free_copy(struct copy *c)
{
    free(c->bootloader);
    free(c->bundle);
}

/* --- sockets and frames ------------------------------------------------------- */

struct conn {
    int fd;
    int network;     /* accepted on the -D listener: PC tools, /ws only */
    int phone;       /* accepted on the -W listener: the NAC page for phones */
    char buf[MAX_REQUEST + 1];
    size_t have;     /* bytes in buf */
    size_t used;     /* bytes of buf already consumed */
};

static int send_all(int fd, const void *data, size_t len)
{
    const char *p = data;
    while (len > 0) {
        ssize_t n = send(fd, p, len, MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

static void set_timeout(int fd, int option, int ms)
{
    struct timeval tv = {ms / 1000, (ms % 1000) * 1000};
    setsockopt(fd, SOL_SOCKET, option, &tv, sizeof tv);
}

/* Server frames are never masked. b0 is the first header byte (FIN and opcode). */
static int ws_send_b0(int fd, int b0, const void *data, size_t len)
{
    uint8_t head[10];
    size_t n = 0;
    head[n++] = (uint8_t)b0;
    if (len < 126) {
        head[n++] = (uint8_t)len;
    } else if (len < 65536) {
        head[n++] = 126;
        head[n++] = (uint8_t)(len >> 8);
        head[n++] = (uint8_t)len;
    } else {
        head[n++] = 127;
        for (int i = 7; i >= 0; i--)
            head[n++] = (uint8_t)((uint64_t)len >> (8 * i));
    }
    if (send_all(fd, head, n) < 0)
        return -1;
    return len ? send_all(fd, data, len) : 0;
}

/* An unfragmented frame. */
static int ws_send(int fd, int opcode, const void *data, size_t len)
{
    return ws_send_b0(fd, 0x80 | opcode, data, len);
}

static int ws_text(int fd, const char *text)
{
    return ws_send(fd, 0x1, text, strlen(text));
}

/* Bytes from the connection: first what is left of the request buffer. */
static int read_exact(struct conn *c, void *out, size_t len)
{
    char *p = out;
    size_t left = c->have - c->used;
    size_t take = left < len ? left : len;
    memcpy(p, c->buf + c->used, take);
    c->used += take;
    p += take;
    len -= take;
    while (len > 0) {
        ssize_t n = recv(c->fd, p, len, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

/*
 * One message from the client (frames are masked). Answers pings. Returns the
 * message length (out is NUL-terminated, malloc'd), 0 for a close, -1 on an
 * error or timeout.
 */
static long ws_read_message(struct conn *c, char **out, size_t max)
{
    char *msg = NULL;
    size_t len = 0;
    *out = NULL;
    for (;;) {
        uint8_t h[2];
        if (read_exact(c, h, 2) < 0)
            goto fail;
        int opcode = h[0] & 0x0F, fin = h[0] & 0x80;
        uint64_t n = h[1] & 0x7F;
        if (n == 126 || n == 127) {
            uint8_t ext[8];
            int k = n == 126 ? 2 : 8;
            if (read_exact(c, ext, (size_t)k) < 0)
                goto fail;
            n = 0;
            for (int i = 0; i < k; i++)
                n = n << 8 | ext[i];
        }
        uint8_t mask[4] = {0, 0, 0, 0};
        if ((h[1] & 0x80) && read_exact(c, mask, 4) < 0)
            goto fail;
        if (n > max || len + n > max)
            goto fail;
        char *payload = malloc((size_t)n + 1);
        if (!payload || read_exact(c, payload, (size_t)n) < 0) {
            free(payload);
            goto fail;
        }
        for (uint64_t i = 0; i < n; i++)
            payload[i] ^= mask[i & 3];
        if (opcode == 0x8) {
            free(payload);
            free(msg);
            return 0;
        }
        if (opcode == 0x9) {
            ws_send(c->fd, 0xA, payload, (size_t)n);
            free(payload);
            continue;
        }
        if (opcode == 0xA) {
            free(payload);
            continue;
        }
        char *grown = realloc(msg, len + (size_t)n + 1);
        if (!grown) {
            free(payload);
            goto fail;
        }
        msg = grown;
        memcpy(msg + len, payload, (size_t)n);
        len += (size_t)n;
        msg[len] = '\0';
        free(payload);
        if (fin) {
            *out = msg;
            return (long)len;
        }
    }
fail:
    free(msg);
    return -1;
}

/* Sends a close frame, then waits up to a second for the client's own close. */
static void ws_close(struct conn *c, int code, const char *reason)
{
    uint8_t frame[2 + 120];
    size_t n = reason ? strlen(reason) : 0;
    if (n > sizeof frame - 2)
        n = sizeof frame - 2;
    frame[0] = (uint8_t)(code >> 8);
    frame[1] = (uint8_t)code;
    if (n)
        memcpy(frame + 2, reason, n);
    if (ws_send(c->fd, 0x8, frame, 2 + n) < 0)
        return;
    set_timeout(c->fd, SO_RCVTIMEO, 1000);
    for (;;) {
        char *msg;
        if (ws_read_message(c, &msg, MAX_API_MESSAGE) <= 0)
            break;
        free(msg);
    }
}

/* --- the HTTP request ---------------------------------------------------------- */

/* The request head (up to the empty line); 0 when complete. */
static int read_request(struct conn *c)
{
    while (c->have < MAX_REQUEST) {
        ssize_t n = recv(c->fd, c->buf + c->have, MAX_REQUEST - c->have, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        c->have += (size_t)n;
        c->buf[c->have] = '\0';
        char *end = strstr(c->buf, "\r\n\r\n");
        if (end) {
            c->used = (size_t)(end + 4 - c->buf);
            return 0;
        }
    }
    return -1;
}

/* A header's value (case-insensitive name), trimmed; 1 when present. */
static int header(const char *head, const char *name, char *out, size_t cap)
{
    size_t len = strlen(name);
    const char *line = strstr(head, "\r\n");
    while (line && line[2] != '\r') {
        line += 2;
        if (strncasecmp(line, name, len) == 0 && line[len] == ':') {
            const char *v = line + len + 1;
            while (*v == ' ' || *v == '\t')
                v++;
            const char *e = strstr(v, "\r\n");
            size_t n = e ? (size_t)(e - v) : strlen(v);
            while (n > 0 && (v[n - 1] == ' ' || v[n - 1] == '\t'))
                n--;
            if (n >= cap)
                n = cap - 1;
            memcpy(out, v, n);
            out[n] = '\0';
            return 1;
        }
        line = strstr(line, "\r\n");
    }
    return 0;
}

/* A query parameter's raw value; 1 when present (also when empty). */
static int param(const char *query, const char *key, char *out, size_t cap)
{
    size_t len = strlen(key);
    const char *p = query;
    while (p && *p) {
        const char *amp = strchr(p, '&');
        size_t n = amp ? (size_t)(amp - p) : strlen(p);
        if (n >= len && strncmp(p, key, len) == 0 && (n == len || p[len] == '=')) {
            const char *v = n == len ? p + n : p + len + 1;
            size_t vn = (size_t)(p + n - v);
            if (vn >= cap)
                vn = cap - 1;
            memcpy(out, v, vn);
            out[vn] = '\0';
            return 1;
        }
        p = amp ? amp + 1 : NULL;
    }
    return 0;
}

static void http_error(int fd, const char *status, const char *text)
{
    char reply[512];
    int n = snprintf(reply, sizeof reply,
                     "HTTP/1.1 %s\r\nContent-Type: text/plain\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n%s",
                     status, strlen(text), text);
    send_all(fd, reply, (size_t)n);
}

/* --- the resources ------------------------------------------------------------- */

static void serve_bootloader(struct conn *c)
{
    struct copy copy;
    if (!load_copy(&copy)) {
        debug("startup socket: no local copy, closing");
        ws_close(c, 1011, "No local app copy");
        return;
    }
    debug("startup socket: bootloader %zu bytes (bundle %s)", copy.bootloader_size, copy.id);
    if (ws_send(c->fd, 0x1, copy.bootloader, copy.bootloader_size) == 0)
        ws_close(c, 1000, NULL);
    free_copy(&copy);
}

/* &offset=N&bundleId=ID of a chunks-v1 request: 1 with both (valid), 0 without
 * an offset, -1 when they aren't valid. */
static int resume_of(const char *query, size_t *resume, char *id, size_t cap)
{
    char offset[24] = "";
    *resume = 0;
    if (!param(query, "offset", offset, sizeof offset))
        return 0;
    int valid = offset[0] != '\0' && param(query, "bundleId", id, cap);
    for (const char *d = offset; valid && *d; d++) {
        if (*d < '0' || *d > '9' || *resume > MAX_FILE)
            valid = 0;
        else
            *resume = *resume * 10 + (size_t)(*d - '0');
    }
    return valid ? 1 : -1;
}

/* chunks-v1: the metadata, then the data from resume in text messages of at
 * most CHUNK bytes; 1 when all was sent */
static int send_chunks(struct conn *c, const char *resource, const char *data, size_t size, size_t resume,
                       const char *id)
{
    char meta[256];
    snprintf(meta, sizeof meta,
             "{\"ok\":true,\"id\":\"%s\",\"type\":\"js\",\"transfer\":\"chunks-v1\","
             "\"totalBytes\":%zu,\"offset\":%zu,\"bundleId\":\"%s\"}",
             resource, size, resume, id);
    int ok = ws_text(c->fd, meta) == 0;
    for (size_t at = resume; ok && at < size; at += CHUNK) {
        size_t n = size - at < CHUNK ? size - at : CHUNK;
        ok = ws_send(c->fd, 0x1, data + at, n) == 0;
    }
    return ok;
}

/* ?nacpage=1[&offset=N&bundleId=ID]: the NAC settings page, always chunks-v1,
 * resumed at N when ID is the page's. */
static void serve_page(struct conn *c, const char *query)
{
    char id[40] = "", page_id[33];
    size_t resume, size = 0;
    if (resume_of(query, &resume, id, sizeof id) < 0) {
        ws_text(c->fd, "{\"ok\":false,\"id\":\"nac-page\",\"error\":\"Invalid page resume request.\"}");
        ws_close(c, 1000, NULL);
        return;
    }
    char *page = load_page(&size, page_id);
    if (!page) {
        ws_text(c->fd, "{\"ok\":false,\"id\":\"nac-page\",\"error\":\"No NAC page.\"}");
        ws_close(c, 1000, NULL);
        return;
    }
    if (strcmp(id, page_id) != 0 || resume >= size)
        resume = 0;
    int ok = send_chunks(c, "nac-page", page, size, resume, page_id);
    debug("NAC page %s: %zu bytes from %zu%s", page_id, size, resume, ok ? "" : ", send failed");
    if (ok)
        ws_close(c, 1000, NULL);
    free(page);
}

/* GET phone.json: what the NAC page shows as a QR code for phones on the NAC's
 * Wi-Fi network: {"on": PHONE=1, "address": "a.b.c.d", "url": "http://a.b.c.d:<-W>/"},
 * address and url null while that interface has no IPv4 address (or there is no
 * -W listener). The interface is unifi0, as in start.d/60-appserver.sh; tests
 * name another in NAC_PHONE_IFACE. */
#define PHONE_IFACE "unifi0"
static int phone_allowed(void);

static int phone_address(char *out, size_t size)
{
    const char *name = getenv("NAC_PHONE_IFACE");
    struct ifreq ifr;
    memset(&ifr, 0, sizeof ifr);
    snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", name && *name ? name : PHONE_IFACE);
    int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return 0;
    int ok = ioctl(fd, SIOCGIFADDR, &ifr) == 0 && ifr.ifr_addr.sa_family == AF_INET;
    close(fd);
    return ok && inet_ntop(AF_INET, &((struct sockaddr_in *)&ifr.ifr_addr)->sin_addr, out, size) != NULL;
}

static char *phone_reply(void)
{
    char address[INET_ADDRSTRLEN] = "", *reply = NULL;
    const char *on = phone_allowed() ? "true" : "false";
    int n = phone_port && phone_address(address, sizeof address) ?
        asprintf(&reply, "{\"ok\":true,\"data\":{\"on\":%s,\"address\":\"%s\",\"url\":\"http://%s:%d/\"}}", on,
                 address, address, phone_port) :
        asprintf(&reply, "{\"ok\":true,\"data\":{\"on\":%s,\"address\":null,\"url\":null}}", on);
    return n < 0 ? NULL : reply;
}

/* GET nacpage.json: whether there is a NAC page, for the web app's NAC button */
static char *page_reply(void)
{
    char id[33], *reply = malloc(256);
    size_t size = 0;
    char *page = load_page(&size, id);
    if (reply && page)
        snprintf(reply, 256, "{\"ok\":true,\"data\":{\"title\":\"NAC\",\"api\":%d,\"size\":%zu,\"id\":\"%s\"}}",
                 SETTINGS_API, size, id);
    else if (reply)
        snprintf(reply, 256, "{\"ok\":false,\"error\":\"no NAC page\"}");
    free(page);
    return reply;
}

static void serve_bundle(struct conn *c, const char *query)
{
    char transfer[16] = "", id[40] = "";
    int chunks = param(query, "transfer", transfer, sizeof transfer) && strcmp(transfer, "chunks-v1") == 0;
    size_t resume = 0;
    int has_offset = 0;
    if (chunks) {
        has_offset = resume_of(query, &resume, id, sizeof id);
        if (has_offset < 0) {
            ws_text(c->fd, "{\"ok\":false,\"error\":\"Invalid app resume request.\"}");
            ws_close(c, 1000, NULL);
            return;
        }
    }
    struct copy copy;
    if (!load_copy(&copy)) {
        debug("bundle: no local copy, closing");
        ws_close(c, 1011, "No local app copy");
        return;
    }
    if (!has_offset || strcmp(id, copy.id) != 0 || resume >= copy.bundle_size)
        resume = 0;
    int ok = 0;
    if (chunks) {
        ok = send_chunks(c, "app-bundle", copy.bundle, copy.bundle_size, resume, copy.id);
    } else {
        ok = ws_send(c->fd, 0x1, copy.bundle, copy.bundle_size) == 0;
    }
    debug("bundle %s: %zu bytes from %zu (%s)%s", copy.id, copy.bundle_size, resume,
          chunks ? "chunks-v1" : "one message", ok ? "" : ", send failed");
    if (ok) {
        pthread_mutex_lock(&check_lock);
        put(served_id, sizeof served_id, copy.id);
        pthread_mutex_unlock(&check_lock);
    }
    if (ok)
        ws_close(c, 1000, NULL);
    free_copy(&copy);
}

/* --- the relay to the bridge (step 3) -------------------------------------------
 *
 * The app sends its API calls (?api=1, one request and one reply) and
 * Telecoding its diagnostic session (/ws) to the address it was loaded from,
 * which is this service when the app came from here. Both are passed through
 * to the bridge the last check found in the start page, frame by frame and
 * unchanged. Without a reachable bridge an API call gets
 * {"ok":false,"error":"bridge-offline"} at once, and /ws is closed with that
 * reason. */

static pthread_mutex_t bridge_lock = PTHREAD_MUTEX_INITIALIZER;
static char known_host[64];  /* from the last check; "" when none (memory only) */
static int known_port;

/* When a connect to the bridge last failed: until then (mono ms, 0 = not), calls are answered
 * bridge-offline at once instead of each waiting RELAY_CONNECT_MS. A silent bridge (Wi-Fi gone)
 * otherwise slows every call, e.g. the Dashboard's 2 s reads to 4 s. */
static uint32_t bridge_down_until;

static void set_known_bridge(const char *host, int port)
{
    __atomic_store_n(&bridge_down_until, 0, __ATOMIC_RELAXED);  /* a fresh look at the start page */
    pthread_mutex_lock(&bridge_lock);
    snprintf(known_host, sizeof known_host, "%s", host);
    known_port = port;
    pthread_mutex_unlock(&bridge_lock);
}

static int known_bridge(char *host, size_t cap, int *port)
{
    pthread_mutex_lock(&bridge_lock);
    snprintf(host, cap, "%s", known_host);
    *port = known_port;
    pthread_mutex_unlock(&bridge_lock);
    return host[0] != '\0';
}

typedef int (*reader_fn)(void *ctx, void *out, size_t len);
static int read_from_client(void *ctx, void *out, size_t len) { return read_exact(ctx, out, len); }
static int read_from_bridge(void *ctx, void *out, size_t len) { return wsc_read_exact(ctx, out, len); }

/* One frame: *b0 = FIN and opcode, the payload unmasked (malloc'd, NUL-terminated). */
static int read_frame(reader_fn rd, void *ctx, int *b0, char **payload, size_t *len)
{
    uint8_t h[2];
    *payload = NULL;
    if (rd(ctx, h, 2) < 0)
        return -1;
    uint64_t n = h[1] & 0x7F;
    if (n == 126 || n == 127) {
        uint8_t ext[8];
        int k = n == 126 ? 2 : 8;
        if (rd(ctx, ext, (size_t)k) < 0)
            return -1;
        n = 0;
        for (int i = 0; i < k; i++)
            n = n << 8 | ext[i];
    }
    uint8_t mask[4] = {0, 0, 0, 0};
    if (((h[1] & 0x80) && rd(ctx, mask, 4) < 0) || n > MAX_RELAY_FRAME)
        return -1;
    char *data = malloc((size_t)n + 1);
    if (!data || rd(ctx, data, (size_t)n) < 0) {
        free(data);
        return -1;
    }
    for (uint64_t i = 0; i < n; i++)
        data[i] ^= mask[i & 3];
    data[n] = '\0';
    *b0 = h[0] & 0x8F;  /* FIN and opcode; no extensions were agreed */
    *payload = data;
    *len = (size_t)n;
    return 0;
}

static void bridge_offline(struct conn *c, int is_api, const char *why)
{
    debug("relay: bridge-offline (%s)", why);
    if (is_api) {
        char *request = NULL;
        set_timeout(c->fd, SO_RCVTIMEO, 5000);
        if (ws_read_message(c, &request, MAX_API_MESSAGE) > 0)
            ws_text(c->fd, "{\"ok\":false,\"error\":\"bridge-offline\"}");
        free(request);
        ws_close(c, 1000, NULL);
    } else {
        ws_close(c, 1011, "bridge-offline");
    }
}

static uint32_t mono_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + ts.tv_nsec / 1000000u);
}

/* wsc_connect() to the bridge, remembering a failed connect for BRIDGE_DOWN_MS. Only a failed
 * connect counts ("can't connect ..."), not a slow reply: a bridge busy with a long command is
 * still there. */
static int bridge_connect(struct wsc *b, const char *host, int port, const char *path, char *err, size_t errcap)
{
    uint32_t now = mono_ms();
    uint32_t until = __atomic_load_n(&bridge_down_until, __ATOMIC_RELAXED);
    if (until && (int32_t)(until - now) > 0) {
        snprintf(err, errcap, "the bridge couldn't be reached a moment ago (retrying in %u ms)",
                 (unsigned)(until - now));
        return -1;
    }
    int rc = wsc_connect(b, host, port, path, RELAY_CONNECT_MS, err, errcap);
    if (rc < 0 && strncmp(err, "can't connect", 13) == 0)
        __atomic_store_n(&bridge_down_until, (mono_ms() + BRIDGE_DOWN_MS) | 1, __ATOMIC_RELAXED);
    else if (rc == 0)
        __atomic_store_n(&bridge_down_until, 0, __ATOMIC_RELAXED);
    return rc;
}

/* A number in the request: "key": 123 (0 when missing). */
static unsigned long request_number(const char *request, const char *key)
{
    const char *p = strstr(request, key);
    if (!p)
        return 0;
    p += strlen(key);
    while (*p == ' ' || *p == ':' || *p == '"')
        p++;
    return strtoul(p, NULL, 10);
}

/* An API call: one request, one reply (the bridge's AppApiWebSocket), passed to the
 * bridge; bridge-offline when it can't be reached. GET canframes.json and
 * GET navigation.json are the NAC's own. */
static void api_call(struct conn *c, const char *path)
{
    char *request = NULL;
    set_timeout(c->fd, SO_RCVTIMEO, 5000);
    long n = ws_read_message(c, &request, MAX_API_MESSAGE);
    if (n <= 0) {
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"canframes.json\"") && strstr(request, "\"GET\"")) {
        char *frames = frames_reply(request_number(request, "\"since\""), request_number(request, "\"run\""),
                                    mono_ms());
        ws_text(c->fd, frames ? frames : "{\"ok\":false,\"error\":\"no memory\"}");
        free(frames);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"media.json\"") && strstr(request, "\"GET\"")) {
        char *media = media_reply(mono_ms());
        ws_text(c->fd, media ? media : "{\"ok\":false,\"error\":\"no memory\"}");
        free(media);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"mediaart.json\"") && strstr(request, "\"GET\"")) {
        char *art = media_art_reply(NULL);
        ws_text(c->fd, art ? art : "{\"ok\":false,\"error\":\"no memory\"}");
        free(art);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"navturn.json\"") && strstr(request, "\"GET\"")) {
        char *image = nav_image_reply(nav_image);
        ws_text(c->fd, image ? image : "{\"ok\":false,\"error\":\"no memory\"}");
        free(image);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"navigation.json\"") && strstr(request, "\"GET\"")) {
        char *nav = nav_reply(mono_ms());
        ws_text(c->fd, nav ? nav : "{\"ok\":false,\"error\":\"no memory\"}");
        free(nav);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"phone.json\"") && strstr(request, "\"GET\"")) {
        char *phone = phone_reply();
        ws_text(c->fd, phone ? phone : "{\"ok\":false,\"error\":\"no memory\"}");
        free(phone);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "\"nacpage.json\"") && strstr(request, "\"GET\"")) {
        char *page = page_reply();
        ws_text(c->fd, page ? page : "{\"ok\":false,\"error\":\"no memory\"}");
        free(page);
        free(request);
        ws_close(c, 1000, NULL);
        return;
    }
    if (strstr(request, "settings.json")) {
        char *settings = NULL;
        if (settings_api(request, &settings)) {
            ws_text(c->fd, settings ? settings : "{\"ok\":false,\"error\":\"no memory\"}");
            free(settings);
            free(request);
            ws_close(c, 1000, NULL);
            return;
        }
    }
    if (strstr(request, "logs.json")) {
        char *logs = NULL;
        if (logcopy_api(request, VERSION, &logs)) {
            ws_text(c->fd, logs ? logs : "{\"ok\":false,\"error\":\"no memory\"}");
            free(logs);
            free(request);
            ws_close(c, 1000, NULL);
            return;
        }
    }
    char host[64], err[200] = "no bridge in the start page (yet)";
    int port = 80;
    char *reply = NULL;
    size_t reply_len = 0;
    struct wsc b;
    if (!known_bridge(host, sizeof host, &port)) {
        refresh_requested = 1;  /* maybe the start page names one by now */
    } else if (bridge_connect(&b, host, port, path, err, sizeof err) == 0) {
        set_timeout(b.fd, SO_RCVTIMEO, RELAY_API_IDLE_MS);
        if (wsc_send(b.fd, 0x81, request, (size_t)n) < 0 ||
            wsc_read_message(&b, &reply, &reply_len, MAX_RELAY_FRAME) <= 0) {
            snprintf(err, sizeof err, "the bridge didn't answer");
            free(reply);
            reply = NULL;
        }
        wsc_close(&b);
    }
    if (reply) {
        debug("api: %.60s answered by %s:%d", request, host, port);
        ws_send(c->fd, 0x1, reply, reply_len);
    } else {
        debug("api: %.60s: bridge-offline (%s)", request, err);
        ws_text(c->fd, "{\"ok\":false,\"error\":\"bridge-offline\"}");
    }
    free(reply);
    free(request);
    ws_close(c, 1000, NULL);
}

static void relay(struct conn *c, const char *path, int is_api)
{
    char host[64], err[200] = "no bridge in the start page (yet)";
    int port = 80;
    struct wsc b;
    if (!known_bridge(host, sizeof host, &port)) {
        refresh_requested = 1;  /* maybe the start page names one by now */
        bridge_offline(c, is_api, err);
        return;
    }
    if (bridge_connect(&b, host, port, path, err, sizeof err) < 0) {
        bridge_offline(c, is_api, err);
        return;
    }
    debug("relay %s to %s:%d", path, host, port);
    set_timeout(c->fd, SO_RCVTIMEO, 15000);
    int bridge_lost = 0;
    for (;;) {
        int from_client = c->have > c->used, from_bridge = b.have > b.used;
        if (!from_client && !from_bridge) {
            struct pollfd p[2] = {{c->fd, POLLIN, 0}, {b.fd, POLLIN, 0}};
            if (poll(p, 2, is_api ? RELAY_API_IDLE_MS : RELAY_IDLE_MS) <= 0)
                break;  /* idle too long: close both */
            from_client = p[0].revents != 0;
            from_bridge = p[1].revents != 0;
        }
        int b0;
        char *data;
        size_t n;
        if (from_bridge) {
            if (read_frame(read_from_bridge, &b, &b0, &data, &n) < 0) {
                bridge_lost = 1;
                break;
            }
            int sent = ws_send_b0(c->fd, b0, data, n);
            free(data);
            if ((b0 & 0x0F) == 0x8) {  /* the bridge closed: so does the client */
                set_timeout(c->fd, SO_RCVTIMEO, 1000);
                if (read_frame(read_from_client, c, &b0, &data, &n) == 0)
                    free(data);
                close(b.fd);
                return;
            }
            if (sent < 0)
                break;
        }
        if (from_client) {
            if (read_frame(read_from_client, c, &b0, &data, &n) < 0)
                break;
            int sent = wsc_send(b.fd, b0, data, n);
            if ((b0 & 0x0F) == 0x8) {  /* the client closed: echo it, and leave the bridge */
                ws_send_b0(c->fd, 0x88, data, n >= 2 ? 2 : 0);
                free(data);
                close(b.fd);
                return;
            }
            free(data);
            if (sent < 0) {
                bridge_lost = 1;
                break;
            }
        }
    }
    wsc_close(&b);
    ws_close(c, bridge_lost ? 1011 : 1000, bridge_lost ? "bridge connection lost" : NULL);
}

enum resource { BOOTLOADER, BUNDLE, PAGE, API, DIAG, ELM327, PSADIAG, REFRESH, STATUS, UNKNOWN, UNSUPPORTED };

/* One client owns the ELM327 at a time: /elm327 (F12) or /ws on the -D listener. */
static pthread_mutex_t adapter_lock = PTHREAD_MUTEX_INITIALIZER;

static void elm327_progress(void *client, const char *state)
{
    struct conn *c = client;
    char event[96];
    snprintf(event, sizeof event, "{\"type\":\"event\",\"state\":\"%s\"}", state);
    ws_text(c->fd, event);
}

/* One connection owns the adapter until it closes or goes idle. */
static void serve_elm327(struct conn *c)
{
    if (pthread_mutex_trylock(&adapter_lock) != 0) {
        ws_close(c, 1013, "ELM327 is in use");
        return;
    }
    struct elm327_session session;
    if (elm327_session_open(&session, elm327_address, elm327_bench) < 0) {
        ws_close(c, 1011, "Bluetooth service unavailable");
        pthread_mutex_unlock(&adapter_lock);
        return;
    }

    /* The client can leave the adapter idle while it chooses a device. */
    set_timeout(c->fd, SO_RCVTIMEO, 120000);
    for (;;) {
        char *command;
        long count = ws_read_message(c, &command, 64);
        if (count <= 0) {
            free(command);
            break;
        }
        char reply[ELM327_REPLY_CAP];
        if ((size_t)count != strlen(command))
            snprintf(reply, sizeof reply, "ERR unsupported command");
        else if (elm327_bench && elm327_is_bench_test(command)) {
            pthread_mutex_lock(&elm327_write_lock);
            if (stop)
                snprintf(reply, sizeof reply, "ERR diagnostic server is stopping");
            else
                elm327_command(&session, command, reply, elm327_progress, c);
            pthread_mutex_unlock(&elm327_write_lock);
        } else
            elm327_command(&session, command, reply, elm327_progress, c);
        explicit_bzero(command, (size_t)count);
        free(command);
        if (ws_text(c->fd, reply) < 0)
            break;
    }
    elm327_session_close(&session);
    pthread_mutex_unlock(&adapter_lock);
}

/*
 * The ELM327 link for /ws, kept ready by psa_keeper() while no client uses the adapter, so a
 * client finds it connected (PyPSADiag gives up on a command after 5 s). Recovery steps:
 * elm327_link.h.
 */
static struct elm327_link psa_link;

static void link_log(const char *message)
{
    say("ELM327: %s", message);
}

static void *psa_keeper(void *arg)
{
    (void)arg;
    int wait_ms = 0;
    while (!stop) {
        if (pthread_mutex_trylock(&adapter_lock) == 0) {
            if (psa_link.tty < 0) {
                int ok = elm327_link_ensure(&psa_link, 60000, link_log) == 0;
                /* After a failure try again soon, then less often. */
                wait_ms = ok ? 2000 : wait_ms < 5000 ? 5000 : wait_ms < 30000 ? wait_ms * 2 : 30000;
            } else {
                elm327_link_check(&psa_link, 30000);
                if (psa_link.tty < 0)
                    say("ELM327: %s stopped answering; reconnecting", psa_link.address);
                wait_ms = 2000;
            }
            pthread_mutex_unlock(&adapter_lock);
        } else {
            wait_ms = 2000;
        }
        for (int slept = 0; slept < wait_ms && !stop; slept += 250) {
            struct timespec step = {.tv_nsec = 250000000};
            nanosleep(&step, NULL);
        }
    }
    return NULL;
}

static void psa_emit(void *client, const char *data, size_t length)
{
    struct conn *c = client;
    ws_send(c->fd, 0x1, data, length);
}

/*
 * /ws on the -D listener: the bridge's diagnostic protocol (elm327_psa.h) over the ELM327, so
 * PyPSADiag's Websocket mode works with ws://<NAC>:<port>/ws. Tester Present runs while the
 * client is quiet.
 */
static void serve_psadiag(struct conn *c)
{
    /* The keeper may be in the middle of a repair: wait for it a little. */
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    until.tv_sec += 20;
    if (pthread_mutex_timedlock(&adapter_lock, &until) != 0) {
        ws_close(c, 1013, "ELM327 is in use or still being repaired");
        return;
    }
    if (elm327_link_ensure(&psa_link, 15000, link_log) < 0) {
        say("PyPSADiag session refused: %s", psa_link.status);
        char reason[121];
        snprintf(reason, sizeof reason, "%.120s", psa_link.status);  /* a close reason is short */
        ws_close(c, 1011, reason);
        pthread_mutex_unlock(&adapter_lock);
        return;
    }
    say("PyPSADiag session on %s", psa_link.address);
    struct elm327_psa psa;
    elm327_psa_init(&psa);
    set_timeout(c->fd, SO_RCVTIMEO, 5000);
    for (;;) {
        if (c->have == c->used) {
            struct pollfd ready = {.fd = c->fd, .events = POLLIN};
            int n = poll(&ready, 1, 250);
            if (n < 0 && errno == EINTR)
                continue;
            if (n < 0)
                break;
            if (n == 0) {
                if (elm327_psa_idle(&psa, &psa_link.diag, psa_link.tty) < 0) {
                    say("PyPSADiag session: the ELM327 stopped answering Tester Present");
                    elm327_link_lost(&psa_link);
                    ws_close(c, 1011, "ELM327 link lost");
                    break;
                }
                continue;
            }
        }
        char *command;
        long count = ws_read_message(c, &command, 8400);
        if (count <= 0) {
            free(command);
            break;
        }
        while (count > 0 && (command[count - 1] == '\r' || command[count - 1] == '\n' || command[count - 1] == ' '))
            command[--count] = '\0';
        debug("PyPSADiag > %.80s", command);
        int status = (size_t)count == strlen(command) && count > 0 ?
            elm327_psa_command(&psa, &psa_link.diag, psa_link.tty, command, psa_emit, c) : 0;
        free(command);
        if (status < 0) {
            say("PyPSADiag session: the ELM327 stopped answering");
            elm327_link_lost(&psa_link);
            ws_close(c, 1011, "ELM327 link lost");
            break;
        }
    }
    say("PyPSADiag session closed");
    pthread_mutex_unlock(&adapter_lock);
}

/* The same rules as the bridge's AppWebSocketEndpoint::GetAppResource. */
/* /?refresh=1: ask for a check now; with &wait=1 answer only when a check that started after
 * the request has finished (or after REFRESH_WAIT_MS), with its result line. */
static void refresh_wait(struct conn *c, const char *query)
{
    char v[8];
    int wait = param(query, "wait", v, sizeof v) && strcmp(v, "1") == 0;
    pthread_mutex_lock(&check_lock);
    unsigned long target = checks_started + 1;
    refresh_requested = 1;
    debug("refresh requested%s", wait ? " (waiting)" : "");
    if (!wait) {
        pthread_mutex_unlock(&check_lock);
        ws_text(c->fd, "{\"ok\":true}");
        ws_close(c, 1000, NULL);
        return;
    }
    struct timespec until;
    clock_gettime(CLOCK_REALTIME, &until);
    until.tv_sec += REFRESH_WAIT_MS / 1000;
    int rc = 0;
    while (checks_finished < target && rc != ETIMEDOUT)
        rc = pthread_cond_timedwait(&check_done, &check_lock, &until);
    char result[400], served[33];
    put(result, sizeof result, checks_finished >= target ? check_result : "");
    put(served, sizeof served, served_id);
    pthread_mutex_unlock(&check_lock);
    struct copy copy;
    char current[33] = "";
    if (load_copy(&copy)) {
        put(current, sizeof current, copy.id);
        free_copy(&copy);
    }
    if (!result[0]) {
        ws_text(c->fd, "{\"ok\":false,\"error\":\"The check didn't finish in time.\"}");
    } else {
        char reply[700];
        size_t n = (size_t)snprintf(reply, sizeof reply, "{\"ok\":true,\"result\":\"");
        for (const char *q = result; *q && n < sizeof reply - 100; q++) {
            if (*q == '"' || *q == '\\')
                reply[n++] = '\\';
            reply[n++] = (*q >= 0x20) ? *q : ' ';
        }
        snprintf(reply + n, sizeof reply - n, "\",\"copy\":\"%s\",\"served\":\"%s\"}", current, served);
        ws_text(c->fd, reply);
    }
    ws_close(c, 1000, NULL);
}

/* /?status=1: the bundle IDs of the copy now and of the bundle last served, at once. */
static void copy_status(struct conn *c)
{
    char served[33], current[33] = "", reply[160];
    pthread_mutex_lock(&check_lock);
    put(served, sizeof served, served_id);
    pthread_mutex_unlock(&check_lock);
    struct copy copy;
    if (load_copy(&copy)) {
        put(current, sizeof current, copy.id);
        free_copy(&copy);
    }
    snprintf(reply, sizeof reply, "{\"ok\":true,\"copy\":\"%s\",\"served\":\"%s\"}", current, served);
    ws_text(c->fd, reply);
    ws_close(c, 1000, NULL);
}

static enum resource resource_of(const char *query)
{
    char v[32];
    if (!query || !*query)
        return BOOTLOADER;
    if (param(query, "report", v, sizeof v) && strcmp(v, "1") == 0)
        return UNSUPPORTED;
    if (param(query, "api", v, sizeof v) && strcmp(v, "1") == 0)
        return API;
    if (param(query, "refresh", v, sizeof v) && strcmp(v, "1") == 0)
        return REFRESH;
    if (param(query, "status", v, sizeof v) && strcmp(v, "1") == 0)
        return STATUS;
    if (param(query, "nacpage", v, sizeof v) && strcmp(v, "1") == 0)
        return PAGE;
    if (!param(query, "resource", v, sizeof v))
        return BOOTLOADER;
    return strcmp(v, "app-bundle") == 0 ? BUNDLE : UNKNOWN;
}

/* --- the -W listener: the NAC page for phones on the bridge's Wi-Fi ------------ */

#define PHONE_CONF "etc/appserver.conf"
#define PHONE_LAUNCHER "share/appserver/nac-page.html"

/* App service's switch (PHONE=1 in etc/appserver.conf), read for every connection so
 * that a change on the NAC page counts at once (apply=live in share/appserver/settings). */
static int phone_allowed(void)
{
    return settings_conf_flag(PHONE_CONF, "PHONE", 0);
}

static void http_reply(int fd, const char *status, const char *type, const char *body, size_t len)
{
    char head[256];
    int n = snprintf(head, sizeof head,
                     "HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %zu\r\nCache-Control: no-store\r\n"
                     "Connection: close\r\n\r\n", status, type, len);
    if (send_all(fd, head, (size_t)n) == 0)
        send_all(fd, body, len);
}

/* GET /logs.zip: the logs as a USB copy has them, streamed (no length: the end of the
 * connection ends it). A slow phone gets SO_SNDTIMEO per write, not for the whole. */
static void serve_logs_zip(struct conn *c)
{
    char head[320], stamp[32];
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    strftime(stamp, sizeof stamp, "%Y-%m-%d_%H-%M-%S", &tm);
    snprintf(head, sizeof head,
             "HTTP/1.1 200 OK\r\nContent-Type: application/zip\r\n"
             "Content-Disposition: attachment; filename=\"nac-logs_%s.zip\"\r\n"
             "Cache-Control: no-store\r\nConnection: close\r\n\r\n", stamp);
    set_timeout(c->fd, SO_SNDTIMEO, 30000);
    if (logcopy_zip(c->fd, VERSION, head) == -2)
        http_error(c->fd, "503 Service Unavailable", "nac-appserver: another log download is running\n");
}

/* A plain GET on the -W listener: / is the launcher, which loads the page from here. */
/* The Origin of a page served from this address: http://<the Host header> */
static int same_origin(const char *head, const char *origin)
{
    char host[128];
    return header(head, "Host", host, sizeof host) && host[0] &&
           strncmp(origin, "http://", 7) == 0 && strcmp(origin + 7, host) == 0;
}

/* POST /update/<name> and GET /update/<job> (upload.h) */
static void serve_update(struct conn *c, const char *method, const char *what)
{
    const char *status = "500 Internal Server Error";
    char *body;
    if (strcmp(method, "POST") == 0) {
        char length[32] = "", origin[256] = "", chunked[32] = "", expect[32] = "";
        char *end = NULL;
        header(c->buf, "Origin", origin, sizeof origin);
        header(c->buf, "Content-Length", length, sizeof length);
        unsigned long long len = strtoull(length, &end, 10);
        /* a page elsewhere must not send the NAC files: only one from this address */
        if (!same_origin(c->buf, origin)) {
            debug("phone: refused upload from origin '%s'", origin);
            http_error(c->fd, "403 Forbidden", "nac-appserver: only the NAC page from this address may send files\n");
            return;
        }
        if (header(c->buf, "Transfer-Encoding", chunked, sizeof chunked) || !length[0] || *end) {
            http_error(c->fd, "411 Length Required", "nac-appserver: Content-Length only\n");
            return;
        }
        if (header(c->buf, "Expect", expect, sizeof expect) && strcasecmp(expect, "100-continue") == 0 &&
            len <= UPLOAD_MAX && upload_name_ok(what))
            send_all(c->fd, "HTTP/1.1 100 Continue\r\n\r\n", 25);
        set_timeout(c->fd, SO_RCVTIMEO, 30000);
        body = upload_receive(c->fd, what, len, c->buf + c->used, c->have - c->used, &status);
    } else {
        body = upload_status(what, &status);
    }
    if (!body) {
        http_error(c->fd, "500 Internal Server Error", "nac-appserver: no memory\n");
        return;
    }
    http_reply(c->fd, status, "application/json", body, strlen(body));
    free(body);
}

static void serve_phone_http(struct conn *c, const char *method, const char *target)
{
    static const char off[] =
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>NAC</title></head>"
        "<body style=\"margin:0;padding:24px;background:#111;color:#fff;font:18px sans-serif\">"
        "<p>Phone access to the NAC page is off.</p>"
        "<p>To switch it on, open the NAC page on the NAC's screen (the NAC button in the bridge app), "
        "select App service and switch on the phone access.</p></body></html>";
    int update = strncmp(target, "/update/", 8) == 0;
    if (strcmp(target, "/") != 0 && strcmp(target, "/logs.zip") != 0 && !update) {
        http_error(c->fd, "404 Not Found", "nac-appserver: not found\n");
        return;
    }
    if (strcmp(method, "GET") != 0 && !update) {
        http_error(c->fd, "405 Method Not Allowed", "nac-appserver: GET only\n");
        return;
    }
    if (!phone_allowed()) {
        http_reply(c->fd, "403 Forbidden", "text/html; charset=utf-8", off, sizeof off - 1);
        return;
    }
    if (strcmp(target, "/logs.zip") == 0) {
        serve_logs_zip(c);
        return;
    }
    if (update) {
        serve_update(c, method, target + 8);
        return;
    }
    char path[512];
    size_t size = 0;
    snprintf(path, sizeof path, "%s/%s", settings_dir(), PHONE_LAUNCHER);
    char *page = load_path(path, &size);
    if (!page) {
        http_error(c->fd, "404 Not Found", "nac-appserver: the NAC page is not installed\n");
        return;
    }
    http_reply(c->fd, "200 OK", "text/html; charset=utf-8", page, size);
    free(page);
}

static void handle(struct conn *c)
{
    set_timeout(c->fd, SO_RCVTIMEO, 3000);
    set_timeout(c->fd, SO_SNDTIMEO, 5000);
    if (read_request(c) < 0)
        return;

    char method[8] = "", target[1024] = "";
    if (sscanf(c->buf, "%7s %1023s", method, target) != 2 ||
        (strcmp(method, "GET") != 0 && !(c->phone && strcmp(method, "POST") == 0))) {
        http_error(c->fd, "405 Method Not Allowed", "nac-appserver: GET only\n");
        return;
    }
    char upgrade[32] = "", key[64], origin[256] = "", version[8] = "";
    if (c->phone && (!header(c->buf, "Upgrade", upgrade, sizeof upgrade) || strcasecmp(upgrade, "websocket") != 0)) {
        target[strcspn(target, "?")] = '\0';
        serve_phone_http(c, method, target);
        return;
    }
    if (!header(c->buf, "Upgrade", upgrade, sizeof upgrade) || strcasecmp(upgrade, "websocket") != 0 ||
        !header(c->buf, "Sec-WebSocket-Key", key, sizeof key)) {
        http_error(c->fd, "400 Bad Request", "nac-appserver: WebSocket only\n");
        return;
    }
    header(c->buf, "Sec-WebSocket-Version", version, sizeof version);
    if (strcmp(version, "13") != 0) {
        http_error(c->fd, "426 Upgrade Required", "nac-appserver: WebSocket version 13 only\n");
        return;
    }
    header(c->buf, "Origin", origin, sizeof origin);
    /* "null": the data: start page. "file://": a page on the NAC's own disk, such as
     * share/appserver/nac-page.html (the NAC settings page on its own); the browser
     * sends that for every file: page. */
    if (c->phone && (!same_origin(c->buf, origin) || !phone_allowed())) {
        debug("phone: refused origin '%s' for %s", origin, target);
        http_error(c->fd, "403 Forbidden", "nac-appserver: only the NAC page from this address may connect\n");
        return;
    }
    if (!any_origin && !c->network && !c->phone && strcmp(origin, "null") != 0 && strcmp(origin, "file://") != 0) {
        debug("refused origin '%s' for %s", origin, target);
        http_error(c->fd, "403 Forbidden", "nac-appserver: only the NAC start page may connect\n");
        return;
    }
    char upstream[1100];  /* the path and query, as the bridge gets them when relayed */
    snprintf(upstream, sizeof upstream, "%s", target);
    char *query = strchr(target, '?');
    if (query)
        *query++ = '\0';
    enum resource what = strcmp(target, "/ws") == 0 ? DIAG : resource_of(query);
    if (elm327_enabled && !query && strcmp(target, "/elm327") == 0)
        what = ELM327;
    /* The -D listener serves PC tools only the diagnostic protocol over the ELM327. */
    if (c->network)
        what = strcmp(target, "/ws") == 0 ? PSADIAG : UNSUPPORTED;
    /* Phones get the NAC page and its API only. */
    if (c->phone && what != PAGE && what != API)
        what = UNSUPPORTED;
    if ((strcmp(target, "/") != 0 && what != DIAG && what != ELM327 && what != PSADIAG) || what == UNSUPPORTED) {
        http_error(c->fd, "400 Bad Request", "nac-appserver: unsupported request\n");
        return;
    }

    char accept_src[64 + sizeof WS_GUID], accept[32];
    uint8_t digest[20];
    snprintf(accept_src, sizeof accept_src, "%s%s", key, WS_GUID);
    sha1(accept_src, strlen(accept_src), digest);
    base64(digest, sizeof digest, accept);
    char reply[256];
    int n = snprintf(reply, sizeof reply,
                     "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     "Sec-WebSocket-Accept: %s\r\n\r\n", accept);
    if (send_all(c->fd, reply, (size_t)n) < 0)
        return;

    switch (what) {
    case BOOTLOADER:
        serve_bootloader(c);
        break;
    case BUNDLE:
        serve_bundle(c, query);
        break;
    case PAGE:
        serve_page(c, query);
        break;
    case API:
        api_call(c, upstream);
        break;
    case DIAG:
        relay(c, upstream, 0);
        break;
    case ELM327:
        serve_elm327(c);
        break;
    case PSADIAG:
        serve_psadiag(c);
        break;
    case REFRESH:
        refresh_wait(c, query);
        break;
    case STATUS:
        copy_status(c);
        break;
    default:
        ws_text(c->fd, "{\"ok\":false,\"id\":null,\"error\":\"Unknown app resource.\"}");
        ws_close(c, 1000, NULL);
        break;
    }
}

static void *client_thread(void *arg)
{
    struct conn *c = arg;
    handle(c);
    close(c->fd);
    free(c);
    pthread_mutex_lock(&clients_lock);
    clients--;
    pthread_mutex_unlock(&clients_lock);
    return NULL;
}

/* --- keeping the copy: the start page and the bridge ------------------------- */


/* Copies src into dst (capacity cap), cut to fit. */
static void put(char *dst, size_t cap, const char *src)
{
    size_t n = strlen(src);
    if (n >= cap)
        n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = '\0';
}

/* The bridge the start page names, as "host" and port; 0 when there is none
 * (what = why, for the log). */
static int start_page_bridge(char *host, size_t cap, int *port, char *what, size_t what_cap)
{
    if (bridge_override) {
        put(host, cap, bridge_override);
        char *colon = strchr(host, ':');
        *port = colon ? atoi(colon + 1) : 80;
        if (colon)
            *colon = '\0';
        snprintf(what, what_cap, "bridge %.63s:%d (-B)", host, *port);
        return 1;
    }
    char cmd[600], line[256], kind[32] = "", url[160] = "";
    snprintf(cmd, sizeof cmd, "%s '%s' 2>&1", DBUS_ENV, urlpsa);
    FILE *f = popen(cmd, "r");
    if (!f) {
        snprintf(what, what_cap, "can't run %.200s", urlpsa);
        return 0;
    }
    host[0] = '\0';
    *port = 80;
    char error[160] = "";
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = '\0';
        if (strncmp(line, "URLPSA_KIND=", 12) == 0)
            put(kind, sizeof kind, line + 12);
        else if (strncmp(line, "URLPSA_HOST=", 12) == 0)
            put(host, cap, line + 12);
        else if (strncmp(line, "URLPSA_PORT=", 12) == 0)
            *port = atoi(line + 12);
        else if (strncmp(line, "URLPSA_URL=", 11) == 0)
            snprintf(url, sizeof url, "%.80s", line + 11);
        else if (strncmp(line, "URLPSA_ERROR=", 13) == 0 || (!kind[0] && !error[0]))
            put(error, sizeof error, line);
    }
    pclose(f);
    if (!kind[0]) {
        snprintf(what, what_cap, "start page not read: %.150s", error[0] ? error : "no answer from nac-urlpsa");
        return 0;
    }
    if ((strcmp(kind, "loader") == 0 || strcmp(kind, "bridge") == 0) && host[0] && *port > 0) {
        snprintf(what, what_cap, "start page: %.31s, bridge %.63s:%d", kind, host, *port);
        return 1;
    }
    snprintf(what, what_cap, "start page: %.31s (%.80s), no bridge to follow", kind, url);
    return 0;
}

/* One check. Logs only what differs from the last check, so a quiet service
 * stays quiet. Returns 0 when the copy is up to date (or there's no bridge). */
static int check(int verbose_result)
{
    static char last[400];
    char host[64], what[300], msg[400];
    int port = 80, rc = 0;
    if (!start_page_bridge(host, sizeof host, &port, what, sizeof what)) {
        put(msg, sizeof msg, what);
        rc = strncmp(what, "start page:", 11) == 0 ? 0 : -1;
        if (rc == 0)
            set_known_bridge("", 0);  /* the start page names no bridge (any more) */
    } else if (no_download) {
        set_known_bridge(host, port);
        snprintf(msg, sizeof msg, "%.300s: not downloading (-n), serving the copy as it is", what);
    } else {
        set_known_bridge(host, port);
        struct copy copy;
        char current[33] = "";
        if (load_copy(&copy)) {
            memcpy(current, copy.id, sizeof current);
            free_copy(&copy);
        }
        struct fetch_result r;
        if (fetch_app(host, port, www, current, &r) < 0) {
            snprintf(msg, sizeof msg, "%.180s: download failed: %.199s", what, r.error);
            rc = -1;
        } else if (r.changed) {
            if (r.resumed)
                snprintf(msg, sizeof msg, "%.280s: downloaded app %s (%zu bytes, continued at %zu)", what, r.id,
                         r.size, r.resumed);
            else
                snprintf(msg, sizeof msg, "%.300s: downloaded app %s (%zu bytes)", what, r.id, r.size);
            last[0] = '\0';  /* always log a download */
        } else {
            snprintf(msg, sizeof msg, "%.300s: app %s is up to date", what, r.id);
        }
    }
    pthread_mutex_lock(&check_lock);
    put(check_result, sizeof check_result, msg);
    pthread_mutex_unlock(&check_lock);
    if (verbose_result)
        printf("%s\n", msg);
    if (strcmp(msg, last) != 0 || verbose) {
        say("%s", msg);
        put(last, sizeof last, msg);
    }
    return rc;
}

static void *keeper_thread(void *arg)
{
    (void)arg;
    /* After a failed check (at boot the Wi-Fi usually isn't up yet), try again
     * sooner: 15 s, doubling up to the normal interval. */
    time_t next = 0;
    int first = 1, retry = RETRY_FIRST, failed = 0;
    while (!stop) {
        if (first || refresh_requested || ((interval > 0 || failed) && time(NULL) >= next)) {
            first = 0;
            refresh_requested = 0;
            pthread_mutex_lock(&check_lock);
            checks_started++;
            pthread_mutex_unlock(&check_lock);
            failed = check(0) != 0;
            pthread_mutex_lock(&check_lock);
            checks_finished = checks_started;
            pthread_cond_broadcast(&check_done);
            pthread_mutex_unlock(&check_lock);
            if (failed) {
                int limit = interval > 0 ? interval : DEFAULT_INTERVAL;
                next = time(NULL) + (retry < limit ? retry : limit);
                retry = retry < limit / 2 ? retry * 2 : limit;
            } else {
                retry = RETRY_FIRST;
                next = time(NULL) + interval;
            }
        }
        sleep(1);
    }
    return NULL;
}

/* --- main ---------------------------------------------------------------------- */

static void write_pidfile(const char *path)
{
    FILE *f = fopen(path, "w");
    if (f) {
        fprintf(f, "%d\n", (int)getpid());
        fclose(f);
    }
}

static void on_signal(int sig) { (void)sig; stop = 1; }
static void on_refresh(int sig) { (void)sig; refresh_requested = 1; }

/* A listening socket on all addresses (-D, -W); -1 after saying why not. */
static int listen_any(int port)
{
    int one = 1;
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_in any;
    memset(&any, 0, sizeof any);
    any.sin_family = AF_INET;
    any.sin_port = htons((uint16_t)port);
    any.sin_addr.s_addr = htonl(INADDR_ANY);
    if (fd >= 0)
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    if (fd < 0 || bind(fd, (struct sockaddr *)&any, sizeof any) < 0 || listen(fd, 4) < 0) {
        fprintf(stderr, "can't listen on port %d: %s\n", port, strerror(errno));
        if (fd >= 0)
            close(fd);
        return -1;
    }
    return fd;
}

int main(int argc, char **argv)
{
    const char *address = DEFAULT_ADDRESS, *pidfile = DEFAULT_PIDFILE, *root = "";
    int port = DEFAULT_PORT, opt, once = 0;
    while ((opt = getopt(argc, argv, "l:P:w:p:u:i:B:s:S:A:T:K:y:E:D:C:L:W:m:MncovV")) != -1) {
        switch (opt) {
        case 'l': address = optarg; break;
        case 'P': port = atoi(optarg); break;
        case 'w': www = optarg; break;
        case 'p': pidfile = optarg; break;
        case 'u': urlpsa = optarg; break;
        case 'i': interval = atoi(optarg); break;
        case 'n': no_download = 1; break;
        case 'B': bridge_override = optarg; break;
        case 's': spy_path = optarg; break;
        case 'S': spy_socket = optarg; break;
        case 'A': nav_socket = optarg; break;
        case 'T': nav_image = optarg; break;
        case 'M': media_off = 1; break;
        case 'K': cluster_conf = optarg; break;
        case 'y': cluster_sink = optarg; break;
        case 'E':
            elm327_enabled = 1;
            elm327_bench = strcmp(optarg, "bench") == 0;
            elm327_address = elm327_bench || strcmp(optarg, "auto") == 0 ? NULL : optarg;
            break;
        case 'D': psa_port = atoi(optarg); break;
        case 'C': settings_root(optarg); break;
        case 'L': root = optarg; logcopy_root(optarg); break;
        case 'W': phone_port = atoi(optarg); break;
        case 'm': return speedlimit_check_file(optarg);
        case 'c': once = 1; break;
        case 'o': any_origin = 1; break;
        case 'v': verbose = 1; break;
        case 'V': printf("nac-appserver %s\n", VERSION); return 0;
        default:
            fprintf(stderr, "usage: %s [-l address] [-P port] [-w www] [-p pidfile] [-u nac-urlpsa] "
                    "[-i seconds] [-B host[:port]] [-s spy-device] [-S spy-socket] [-A nav-socket] [-K settings] [-y sink] "
                    "[-E auto|bench|bluetooth-address] [-D port] [-C custom-dir] [-L root] [-W port] [-m speed-map] [-n] [-c] [-o] [-v] [-V]\n", argv[0]);
            return 2;
        }
    }
    if (elm327_enabled && (strcmp(address, DEFAULT_ADDRESS) != 0 ||
        (elm327_address && !bt_valid_address(elm327_address)))) {
        fprintf(stderr, "-E requires auto, bench, or a Bluetooth MAC address and a loopback listener\n");
        return 2;
    }
    if (psa_port && (!elm327_enabled || elm327_bench || psa_port < 1 || psa_port > 65535)) {
        fprintf(stderr, "-D requires -E auto or a Bluetooth MAC address, and a port\n");
        return 2;
    }
    if (phone_port < 0 || phone_port > 65535 || (phone_port && (phone_port == port || phone_port == psa_port))) {
        fprintf(stderr, "-W requires a port of its own\n");
        return 2;
    }
    srand((unsigned)time(NULL) ^ (unsigned)getpid());
    signal(SIGPIPE, SIG_IGN);
    if (once)
        return check(1) == 0 ? 0 : 1;

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_signal;  /* no SA_RESTART: accept() returns on a signal */
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sa.sa_handler = on_refresh;
    sa.sa_flags = SA_RESTART;
    sigaction(SIGUSR1, &sa, NULL);

    int srv = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    int one = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in sin;
    memset(&sin, 0, sizeof sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons((uint16_t)port);
    if (inet_pton(AF_INET, address, &sin.sin_addr) != 1) {
        fprintf(stderr, "bad address %s\n", address);
        return 2;
    }
    if (srv < 0 || bind(srv, (struct sockaddr *)&sin, sizeof sin) < 0 || listen(srv, 16) < 0) {
        fprintf(stderr, "can't listen on %s:%d: %s\n", address, port, strerror(errno));
        return 1;
    }
    /* -D and -W: all addresses; the start script opens the ports in the NAC's firewall. */
    int psa_srv = psa_port ? listen_any(psa_port) : -1;
    int phone_srv = phone_port ? listen_any(phone_port) : -1;
    if ((psa_port && psa_srv < 0) || (phone_port && phone_srv < 0))
        return 1;
    write_pidfile(pidfile);
    if (spy_path && *spy_path)
        spy_start(spy_path, spy_socket);
    nav_start(nav_socket);
    if (!media_off)
        media_start();
    cluster_signals(cluster_conf, SIGMAP_OS_RELEASE);  /* the speed limit needs them too */
    if (nav_socket && *nav_socket)
        cluster_start(cluster_conf, cluster_sink);
    speedlimit_start();
    dltlog_start(cluster_conf, root);
    say("nac-appserver %s on %s:%d, www %s", VERSION, address, port, www);
    if (psa_port) {
        say("ELM327 for PC tools on ws://<NAC>:%d/ws", psa_port);
        elm327_link_init(&psa_link, elm327_address, NULL);
    }
    if (phone_port)
        say("NAC page for phones on http://<NAC>:%d/ (while PHONE=1 in %s)", phone_port, PHONE_CONF);

    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 128 * 1024);
    pthread_t keeper;
    if (pthread_create(&keeper, &attr, keeper_thread, NULL) != 0)
        say("can't start the copy keeper: %s", strerror(errno));
    pthread_t link_keeper;
    if (psa_port && pthread_create(&link_keeper, &attr, psa_keeper, NULL) != 0)
        say("can't start the ELM327 keeper: %s", strerror(errno));
    while (!stop) {
        enum { ON_LOCAL, ON_NETWORK, ON_PHONE } kinds[3] = {ON_LOCAL};
        struct pollfd listeners[3] = {{.fd = srv, .events = POLLIN}};
        nfds_t count = 1;
        if (psa_srv >= 0) {
            kinds[count] = ON_NETWORK;
            listeners[count++] = (struct pollfd){.fd = psa_srv, .events = POLLIN};
        }
        if (phone_srv >= 0) {
            kinds[count] = ON_PHONE;
            listeners[count++] = (struct pollfd){.fd = phone_srv, .events = POLLIN};
        }
        if (poll(listeners, count, -1) < 0) {
            if (errno != EINTR)
                say("poll: %s", strerror(errno));
            continue;
        }
        nfds_t ready = 0;
        while (ready + 1 < count && !(listeners[ready].revents & POLLIN))
            ready++;
        int network = kinds[ready] == ON_NETWORK, phone = kinds[ready] == ON_PHONE;
        int fd = accept4(listeners[ready].fd, NULL, NULL, SOCK_CLOEXEC);
        if (fd < 0) {
            if (errno != EINTR)
                say("accept: %s", strerror(errno));
            continue;
        }
        setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        pthread_mutex_lock(&clients_lock);
        int busy = clients >= MAX_CLIENTS;
        if (!busy)
            clients++;
        pthread_mutex_unlock(&clients_lock);
        struct conn *c = busy ? NULL : calloc(1, sizeof *c);
        pthread_t t;
        if (!c) {
            close(fd);
            if (!busy) {
                pthread_mutex_lock(&clients_lock);
                clients--;
                pthread_mutex_unlock(&clients_lock);
            }
            continue;
        }
        c->fd = fd;
        c->network = network;
        c->phone = phone;
        if (pthread_create(&t, &attr, client_thread, c) != 0) {
            close(fd);
            free(c);
            pthread_mutex_lock(&clients_lock);
            clients--;
            pthread_mutex_unlock(&clients_lock);
        }
    }
    /* Let a started bench write finish its restoration when the SSH launcher exits. */
    pthread_mutex_lock(&elm327_write_lock);
    pthread_mutex_unlock(&elm327_write_lock);
    dltlog_stop();
    navmute_end();
    unlink(pidfile);
    return 0;
}
