/* nac-aawifi: wireless Android Auto research (AA_WIRELESS.md).
 *
 *   nac-aawifi rfcomm TTY IP PORT SSID KEYFILE BSSID [SECONDS]
 *       The car's half of the Bluetooth handshake on TTY (the pty of the SPP
 *       port that serves Android Auto's UUID): sends WifiStartRequest (IP,
 *       PORT), answers WifiInfoRequest with WifiInfoResponse (SSID, the key
 *       read from KEYFILE, BSSID, WPA2 personal, dynamic access point), and
 *       logs every message the phone sends, for SECONDS (default 20).
 *   nac-aawifi listen PORT [SECONDS]
 *       Accepts TCP connections on PORT and logs who connects and the first
 *       bytes they send (the phone's Android Auto stream), for SECONDS
 *       (default 300).
 *   nac-aawifi daemon [CONF]
 *       Wireless Android Auto for good (started by start.d/66-aawifi.sh;
 *       settings in CONF, default /Data/mnt-wt/custom/etc/aawifi.conf): when
 *       the phone opens the MIP port (the patched Bluetooth service), switches
 *       the hotspot on and the NAC's Wi-Fi client off (aawifi-helper.sh), asks
 *       the Android Auto service for a session on the wireless device path
 *       (libnac-aawifi.so takes it from there) and does the handshake. When no
 *       session runs and the phone is gone for IDLE seconds, puts the hotspot
 *       and the client back. Logs to stdout.
 *       When it is stopped with the hotspot on (66-aawifi.sh restarting it), it
 *       leaves the hotspot and the client as they are, for the next daemon
 *       (HANDOVER): a running session isn't cut. 66-aawifi.sh puts them back
 *       itself when wireless is switched off.
 *       RESCUE=1: a Bluetooth restart, once, when the NAC's Bluetooth seems
 *       stuck (seen after a session died badly or AndroidAutoApp was
 *       restarted; only a restart of bluetooth.service cleared it):
 *         - a phone that has used wireless Android Auto before (PHONES_FILE)
 *           stays connected for STUCK seconds without opening MIP, or
 *         - the Bluetooth service logged a phone connecting (its journal line
 *           "BTPhoneConnected") but for STUCK seconds no phone became
 *           connected and MIP stayed closed (the phone shows "Connecting";
 *           only when some phone has used wireless Android Auto here).
 *       Never during a call, while it rings, or while any Android Auto
 *       session runs; not again until MIP opens or no phone is around for 5
 *       minutes.
 *   nac-aawifi client-watch [CONF]
 *       Only the daemon's check of the NAC's own Wi-Fi client (RESCUE): every
 *       5 minutes, back on its saved network if it's in range; after 2 failed
 *       connects in a row, the Wi-Fi chip reset. Run by 66-aawifi.sh while
 *       wireless Android Auto is off (WIRELESS=0, RESCUE=1).
 *
 * Messages on the Bluetooth channel: 2 bytes payload length, 2 bytes message
 * ID (both big-endian), then a protobuf payload. IDs: 1 WifiStartRequest,
 * 2 WifiInfoRequest, 3 WifiInfoResponse, 4 WifiVersionRequest,
 * 5 WifiVersionResponse, 6 WifiConnectStatus, 7 WifiStartResponse. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#include "../../../common/wire.h"
#include "../../appserver/src/hash.h"

enum { WIFI_START_REQUEST = 1, WIFI_INFO_REQUEST, WIFI_INFO_RESPONSE, WIFI_VERSION_REQUEST,
       WIFI_VERSION_RESPONSE, WIFI_CONNECT_STATUS, WIFI_START_RESPONSE };
enum { SECURITY_WPA2_PERSONAL = 8, ACCESS_POINT_DYNAMIC = 1 };

static const char *message_name(unsigned id)
{
    static const char *names[] = {"?", "WifiStartRequest", "WifiInfoRequest", "WifiInfoResponse",
                                  "WifiVersionRequest", "WifiVersionResponse", "WifiConnectStatus",
                                  "WifiStartResponse"};
    return id < sizeof names / sizeof names[0] ? names[id] : "?";
}

static void stamp(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm tm;
    localtime_r(&ts.tv_sec, &tm);
    printf("%02d:%02d:%02d.%03ld ", tm.tm_hour, tm.tm_min, tm.tm_sec, ts.tv_nsec / 1000000);
}

static void hexdump(const unsigned char *p, size_t n)
{
    for (size_t i = 0; i < n; i++)
        printf("%02x%s", p[i], i + 1 < n ? " " : "");
}

/* ---- protobuf, the few bits needed ---------------------------------------- */

struct buf { unsigned char d[512]; size_t n; };

static void put_varint(struct buf *b, unsigned long v)
{
    do {
        unsigned char c = v & 0x7f;
        v >>= 7;
        if (b->n < sizeof b->d)
            b->d[b->n++] = c | (v ? 0x80 : 0);
    } while (v);
}

static void put_string(struct buf *b, unsigned field, const char *s)
{
    size_t len = strlen(s);
    put_varint(b, field << 3 | 2);
    put_varint(b, len);
    if (b->n + len <= sizeof b->d) {
        memcpy(b->d + b->n, s, len);
        b->n += len;
    }
}

static void put_uint(struct buf *b, unsigned field, unsigned long v)
{
    put_varint(b, field << 3 | 0);
    put_varint(b, v);
}

/* Prints the fields of a protobuf message (varints and strings, one level) */
static void print_fields(const unsigned char *p, size_t n)
{
    size_t i = 0;
    while (i < n) {
        unsigned long key = 0, v = 0;
        int shift = 0;
        while (i < n) { key |= (unsigned long)(p[i] & 0x7f) << shift; shift += 7; if (!(p[i++] & 0x80)) break; }
        unsigned field = key >> 3, type = key & 7;
        if (type == 0) {
            shift = 0;
            while (i < n) { v |= (unsigned long)(p[i] & 0x7f) << shift; shift += 7; if (!(p[i++] & 0x80)) break; }
            printf(" [%u]=%lu", field, v);
        } else if (type == 2) {
            shift = 0;
            while (i < n) { v |= (unsigned long)(p[i] & 0x7f) << shift; shift += 7; if (!(p[i++] & 0x80)) break; }
            if (v > n - i) v = n - i;
            printf(" [%u]=\"", field);
            for (size_t k = 0; k < v; k++) putchar(p[i + k] >= 32 && p[i + k] < 127 ? p[i + k] : '.');
            putchar('"');
            i += v;
        } else {
            printf(" [%u] type %u, stop", field, type);
            return;
        }
    }
}

/* ---- the Bluetooth channel -------------------------------------------------- */

static int write_all(int fd, const unsigned char *p, size_t n)
{
    while (n) {
        ssize_t w = write(fd, p, n);
        if (w < 0) {
            if (errno == EINTR || errno == EAGAIN) { usleep(1000); continue; }
            return -1;
        }
        p += w;
        n -= (size_t)w;
    }
    return 0;
}

static int send_message(int fd, unsigned id, const struct buf *payload)
{
    unsigned char head[4] = {(unsigned char)(payload->n >> 8), (unsigned char)payload->n,
                             (unsigned char)(id >> 8), (unsigned char)id};
    unsigned char all[4 + sizeof payload->d];
    memcpy(all, head, 4);
    memcpy(all + 4, payload->d, payload->n);
    stamp();
    printf("-> %s (%u), %zu bytes:", message_name(id), id, payload->n);
    print_fields(payload->d, payload->n);
    printf("\n");
    fflush(stdout);
    return write_all(fd, all, 4 + payload->n);
}

/* Reads exactly n bytes before the deadline; 0 when done, -1 on timeout or error */
static int read_exact(int fd, unsigned char *p, size_t n, time_t deadline)
{
    while (n) {
        int left = (int)(deadline - time(NULL));
        if (left <= 0)
            return -1;
        struct pollfd pfd = {.fd = fd, .events = POLLIN};
        int r = poll(&pfd, 1, left * 1000);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            return -1;
        }
        ssize_t got = read(fd, p, n);
        if (got <= 0) {
            if (got < 0 && (errno == EINTR || errno == EAGAIN)) continue;
            return -1;
        }
        p += got;
        n -= (size_t)got;
    }
    return 0;
}

/* The car's half of the handshake on tty. Returns 2 when the phone reported
 * WifiConnectStatus (it joined the Wi-Fi), 1 when WifiInfoResponse went out,
 * 0 when the phone never asked, -1 when the tty failed. */
static int handshake(const char *tty, const char *ip, long port, const char *ssid, const char *key,
                     const char *bssid, int seconds)
{
    int fd = open(tty, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) {
        stamp();
        printf("rfcomm: can't open %s (%s)\n", tty, strerror(errno));
        return -1;
    }
    struct termios t;
    if (tcgetattr(fd, &t) == 0) {
        cfmakeraw(&t);
        tcsetattr(fd, TCSANOW, &t);
    }
    tcflush(fd, TCIOFLUSH);

    struct buf start = {.n = 0};
    put_string(&start, 1, ip);
    put_uint(&start, 2, (unsigned long)port);
    if (send_message(fd, WIFI_START_REQUEST, &start) < 0) {
        stamp();
        printf("rfcomm: write failed (%s)\n", strerror(errno));
        close(fd);
        return -1;
    }

    time_t deadline = time(NULL) + seconds;
    int result = 0;
    while (result < 2) {
        unsigned char head[4], payload[1024];
        if (read_exact(fd, head, 4, deadline) < 0)
            break;
        unsigned len = (unsigned)head[0] << 8 | head[1], id = (unsigned)head[2] << 8 | head[3];
        if (len > sizeof payload) {
            stamp();
            printf("<- id %u with length %u: too long, stop (raw header ", id, len);
            hexdump(head, 4);
            printf(")\n");
            break;
        }
        if (read_exact(fd, payload, len, deadline) < 0) {
            stamp();
            printf("<- %s (%u): only part of %u bytes arrived\n", message_name(id), id, len);
            break;
        }
        stamp();
        printf("<- %s (%u), %u bytes:", message_name(id), id, len);
        print_fields(payload, len);
        printf("  (hex ");
        hexdump(payload, len);
        printf(")\n");
        fflush(stdout);
        if (id == WIFI_INFO_REQUEST) {
            struct buf info = {.n = 0};
            put_string(&info, 1, ssid);
            put_string(&info, 2, key);
            put_string(&info, 3, bssid);
            put_uint(&info, 4, SECURITY_WPA2_PERSONAL);
            put_uint(&info, 5, ACCESS_POINT_DYNAMIC);
            /* the key isn't printed: log a copy without it */
            struct buf shown = {.n = 0};
            put_string(&shown, 1, ssid);
            put_string(&shown, 2, "<key>");
            put_string(&shown, 3, bssid);
            put_uint(&shown, 4, SECURITY_WPA2_PERSONAL);
            put_uint(&shown, 5, ACCESS_POINT_DYNAMIC);
            unsigned char head2[4] = {(unsigned char)(info.n >> 8), (unsigned char)info.n, 0, WIFI_INFO_RESPONSE};
            stamp();
            printf("-> %s (%u), %zu bytes:", message_name(WIFI_INFO_RESPONSE), WIFI_INFO_RESPONSE, info.n);
            print_fields(shown.d, shown.n);
            printf("\n");
            fflush(stdout);
            if (write_all(fd, head2, 4) < 0 || write_all(fd, info.d, info.n) < 0) {
                stamp();
                printf("rfcomm: write failed (%s)\n", strerror(errno));
                break;
            }
            result = 1;
        } else if (id == WIFI_CONNECT_STATUS && result == 1) {
            result = 2;
        }
    }
    stamp();
    printf("rfcomm: done (%s)\n", result == 2 ? "the phone joined the Wi-Fi" :
                                  result == 1 ? "WifiInfoResponse sent" : "no WifiInfoRequest");
    close(fd);
    return result;
}

static int read_key(const char *path, char *key, size_t size)
{
    FILE *kf = fopen(path, "r");
    if (!kf)
        return -1;
    int ok = fgets(key, (int)size, kf) != NULL;
    fclose(kf);
    if (!ok)
        return -1;
    key[strcspn(key, "\r\n")] = 0;
    return key[0] ? 0 : -1;
}

static int run_rfcomm(int argc, char **argv)
{
    if (argc < 8) {
        fprintf(stderr, "usage: nac-aawifi rfcomm TTY IP PORT SSID KEYFILE BSSID [SECONDS]\n");
        return 2;
    }
    char key[128];
    if (read_key(argv[6], key, sizeof key) < 0) {
        fprintf(stderr, "can't read the key from %s\n", argv[6]);
        return 1;
    }
    return handshake(argv[2], argv[3], atol(argv[4]), argv[5], key, argv[7], argc > 8 ? atoi(argv[8]) : 20) < 0;
}

/* ---- the TCP side ------------------------------------------------------------ */

static int run_listen(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: nac-aawifi listen PORT [SECONDS]\n");
        return 2;
    }
    int port = atoi(argv[2]);
    int seconds = argc > 3 ? atoi(argv[3]) : 300;
    int s = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons((unsigned short)port),
                            .sin_addr.s_addr = htonl(INADDR_ANY)};
    if (s < 0 || bind(s, (struct sockaddr *)&a, sizeof a) < 0 || listen(s, 4) < 0) {
        perror("listen");
        return 1;
    }
    stamp();
    printf("listen: TCP %d for %d s\n", port, seconds);
    fflush(stdout);
    time_t end = time(NULL) + seconds;
    while (time(NULL) < end) {
        struct pollfd pfd = {.fd = s, .events = POLLIN};
        if (poll(&pfd, 1, 1000) <= 0)
            continue;
        struct sockaddr_in peer;
        socklen_t pl = sizeof peer;
        int c = accept(s, (struct sockaddr *)&peer, &pl);
        if (c < 0)
            continue;
        stamp();
        printf("listen: connection from %s:%d\n", inet_ntoa(peer.sin_addr), ntohs(peer.sin_port));
        fflush(stdout);
        unsigned char b[256];
        time_t until = time(NULL) + 10;
        size_t total = 0;
        while (time(NULL) < until && total < 4096) {
            struct pollfd cp = {.fd = c, .events = POLLIN};
            if (poll(&cp, 1, 1000) <= 0)
                continue;
            ssize_t n = read(c, b, sizeof b);
            if (n <= 0)
                break;
            stamp();
            printf("listen: %zd bytes: ", n);
            hexdump(b, (size_t)(n > 64 ? 64 : n));
            printf("%s\n", n > 64 ? " ..." : "");
            fflush(stdout);
            total += (size_t)n;
        }
        stamp();
        printf("listen: closing after %zu bytes (nothing answers the Android Auto stream yet)\n", total);
        fflush(stdout);
        close(c);
    }
    close(s);
    return 0;
}

/* ---- the daemon ------------------------------------------------------------------ */

#define DEFAULT_CONF "/Data/mnt-wt/custom/etc/aawifi.conf"
#define SESSION_FILE "/tmp/nac-aawifi.session"  /* written by libnac-aawifi.so */
#define WIRELESS_URL "usb:///dev/bus/usb/999/001" /* the hook's made-up device path */
#define BT "com.contiautomotive.Bluetooth.MgrService"
#define MIP_PATH "/com/contiautomotive/serial/spp/local/MIP"
#define SERIAL_DEVICE "com.contiautomotive.Serial.Device"
#define AAP "com.contiautomotive.AAPService"
#define AAP_PATH "/com/contiautomotive/AAPService"
#define AAP_DEVICE "com.contiautomotive.AAPService.CEDevice"

struct settings {
    char ssid[64], key_file[256], helper[256];
    int port, client_off, idle, rescue, stuck;
};

/* KEY=value lines; " #" starts a comment; the last one wins */
static void read_settings(const char *path, struct settings *st)
{
    snprintf(st->ssid, sizeof st->ssid, "NAC-AndroidAuto");
    snprintf(st->key_file, sizeof st->key_file, "/Data/mnt-wt/custom/etc/aawifi.key");
    snprintf(st->helper, sizeof st->helper, "/Data/mnt-wt/custom/bin/aawifi-helper.sh");
    st->port = 5288;
    st->client_off = 1;
    st->idle = 120;
    st->rescue = 1;
    st->stuck = 90;
    FILE *f = fopen(path, "r");
    if (!f)
        return;
    char line[512];
    while (fgets(line, sizeof line, f)) {
        char *c = strstr(line, " #");
        if (c)
            *c = 0;
        line[strcspn(line, "\r\n")] = 0;
        char *eq = strchr(line, '=');
        if (!eq || line[0] == '#')
            continue;
        *eq = 0;
        char *k = line, *v = eq + 1;
        while (*k == ' ' || *k == '\t') k++;
        for (char *e = k + strlen(k); e > k && (e[-1] == ' ' || e[-1] == '\t'); ) *--e = 0;
        while (*v == ' ' || *v == '\t') v++;
        for (char *e = v + strlen(v); e > v && (e[-1] == ' ' || e[-1] == '\t'); ) *--e = 0;
        if (!strcmp(k, "SSID") && *v)
            snprintf(st->ssid, sizeof st->ssid, "%s", v);
        else if (!strcmp(k, "KEY_FILE") && *v)
            snprintf(st->key_file, sizeof st->key_file, "%s", v);
        else if (!strcmp(k, "PORT") && atoi(v) > 0)
            st->port = atoi(v);
        else if (!strcmp(k, "CLIENT_OFF"))
            st->client_off = atoi(v) != 0;
        else if (!strcmp(k, "IDLE") && atoi(v) >= 10)
            st->idle = atoi(v);
        else if (!strcmp(k, "RESCUE"))
            st->rescue = atoi(v) != 0;
        else if (!strcmp(k, "STUCK") && atoi(v) >= 30)
            st->stuck = atoi(v);
    }
    fclose(f);
}

#define HANDOVER "/run/nac-aawifi/handover"          /* "AP CLIENT_OFF" left for the next daemon */
#define PHONES_FILE "/Data/mnt-wt/custom/etc/aawifi.phones" /* phones that used wireless Android Auto */
#define TEL "com.contiautomotive.TelephonyService"
#define TEL_PATH "/com/contiautomotive/TelephonyService/TSObject"
#define TEL_PLUGINS "com.contiautomotive.TelephonyService.PluginManager"
#define TEL_CALLS "com.contiautomotive.TelephonyService.BasicCall"
#define TEL_PHONE "com.contiautomotive.PhonePlugin_BT"     /* the Bluetooth phone's id there */

static int session_running(void)
{
    char b[4] = "";
    FILE *f = fopen(SESSION_FILE, "r");
    if (!f)
        return 0;
    int ok = fgets(b, sizeof b, f) != NULL;
    fclose(f);
    return ok && b[0] == '1';
}

/* The MIP port's status (1 connected, 0 not) or -1 when the call failed */
static int mip_status(struct dbus_bus *bus)
{
    struct dbus_message m;
    if (dbus_call(bus, BT, MIP_PATH, SERIAL_DEVICE, "GetStatus", NULL, NULL, &m) < 0)
        return -1;
    int on = dbus_u32(&m.body) != 0;
    int bad = m.body.bad;
    dbus_free(&m);
    return bad ? -1 : on;
}

static int mip_pty(struct dbus_bus *bus, char *pty, size_t size)
{
    struct dbus_message m;
    if (dbus_call(bus, BT, MIP_PATH, SERIAL_DEVICE, "GetName", NULL, NULL, &m) < 0)
        return -1;
    const char *n = dbus_string(&m.body);
    snprintf(pty, size, "%s", n && !m.body.bad ? n : "");
    dbus_free(&m);
    return pty[0] ? 0 : -1;
}

/* CEDevice.connect(WIRELESS_URL, 1): the service starts its session, and the
 * hook's LaunchAOA waits up to 20 s for the phone's TCP connection. Returns the
 * service's answer (0 started; 6 it thinks a session is still there), or -1. */
static int connect_once(struct dbus_bus *bus)
{
    struct dbus_buffer body = {0};
    dbus_put_string(&body, WIRELESS_URL);
    dbus_put_u32(&body, 1);
    struct dbus_message m;
    if (dbus_call(bus, AAP, AAP_PATH, AAP_DEVICE, "connect", "si", &body, &m) < 0) {
        stamp();
        printf("daemon: CEDevice.connect failed\n");
        return -1;
    }
    int rc = (int)dbus_u32(&m.body);
    const char *id = dbus_string(&m.body);
    stamp();
    printf("daemon: CEDevice.connect(%s): %d %s\n", WIRELESS_URL, rc, id && !m.body.bad ? id : "");
    dbus_free(&m);
    return rc;
}

static int aa_session_any(struct dbus_bus *bus);

/* After a session that ended badly (the phone gone from the Wi-Fi mid-session)
 * the service answered every connect and disconnect with 6 while reporting no
 * session (state 4), until it was restarted: then restart it (the hook comes
 * back with it, its drop-in is in /run) and try once more. */
static void start_session(struct dbus_bus *bus)
{
    if (connect_once(bus) != 6 || aa_session_any(bus))
        return;
    stamp();
    printf("daemon: the Android Auto service refuses a session but has none: restarting it\n");
    int rc = system("systemctl restart oip-pi-androidauto.service");
    for (int i = 0; i < 20 && system("pidof conn_AndroidAutoProjection.out > /dev/null") != 0; i++)
        sleep(1);
    sleep(4);  /* its D-Bus service and the hook's listener */
    stamp();
    printf("daemon: Android Auto service restarted (%d)\n", rc == -1 ? -1 : WEXITSTATUS(rc));
    connect_once(bus);
}

static int interface_address(const char *ifname, char *ip, size_t size)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0)
        return -1;
    struct ifreq r;
    memset(&r, 0, sizeof r);
    snprintf(r.ifr_name, sizeof r.ifr_name, "%s", ifname);
    int rc = ioctl(s, SIOCGIFADDR, &r);
    close(s);
    if (rc < 0)
        return -1;
    snprintf(ip, size, "%s", inet_ntoa(((struct sockaddr_in *)&r.ifr_addr)->sin_addr));
    return 0;
}

/* The hotspot really on: unifi1 in access point mode with an address. The
 * address alone isn't enough, wifimgr leaves it after ApDisable. The daemon
 * can't go by its own ap_on alone: a restart of wifi.service (bench
 * 2026-12-09) or the NAC's own hotspot switch takes the hotspot away without
 * telling it, and the phone then got the details of a network that wasn't
 * there. SIOCGIWMODE is what iwconfig shows as "Mode:Master". */
static int hotspot_up(void)
{
    char ip[32];
    if (interface_address("unifi1", ip, sizeof ip) < 0)
        return 0;
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s < 0)
        return 0;
    struct {
        char name[16];
        unsigned int mode;           /* struct iwreq: the name, then the union (u.mode) */
        unsigned char rest[12];
    } w;
    memset(&w, 0, sizeof w);
    snprintf(w.name, sizeof w.name, "unifi1");
    int rc = ioctl(s, 0x8B07 /* SIOCGIWMODE */, &w);
    close(s);
    return rc == 0 && w.mode == 3 /* IW_MODE_MASTER */;
}

static void read_line(const char *path, char *out, size_t size)
{
    out[0] = 0;
    FILE *f = fopen(path, "r");
    if (f) {
        if (fgets(out, (int)size, f))
            out[strcspn(out, "\r\n")] = 0;
        fclose(f);
    }
}

static int helper_rc(const struct settings *st, const char *what)
{
    char cmd[640];
    snprintf(cmd, sizeof cmd, "sh %s %s '%s' '%s'", st->helper, what, st->ssid, st->key_file);
    int rc = system(cmd);
    return rc == -1 ? -1 : WEXITSTATUS(rc);
}

static int helper(const struct settings *st, const char *what)
{
    int rc = helper_rc(st, what);
    stamp();
    printf("daemon: helper %s: %d\n", what, rc);
    return rc;
}

/* The hotspot went away without the daemon (hotspot_up): take its config out of
 * wifimgr's way (the NAC's own hotspot must not come up with our SSID and key),
 * put the client back if the daemon took it off, and start afresh next time. */
static void hotspot_lost(const struct settings *st, int *ap_on, int *client_off)
{
    stamp();
    printf("daemon: the hotspot is gone (wifimgr restarted or switched it off): starting it afresh next time\n");
    helper(st, "ap-lost");
    *ap_on = 0;
    if (*client_off) {
        helper(st, "client-on");
        *client_off = 0;
    }
}

/* ---- the connected phone (TelephonyService) ---- */

static int tel_call(struct dbus_bus *bus, const char *interface, const char *member, struct dbus_message *m)
{
    struct dbus_buffer body = {0};
    dbus_put_string(&body, TEL_PHONE);
    return dbus_call(bus, TEL, TEL_PATH, interface, member, "s", &body, m);
}

/* connected: 2 when the Bluetooth phone is connected; mac: its address (12 hex
 * digits); busy: a call or ringing. 0, or -1 when the service didn't answer. */
static int phone_state(struct dbus_bus *bus, int *connected, char *mac, size_t size, int *busy)
{
    struct dbus_message m;
    *connected = 0;
    *busy = 0;
    mac[0] = 0;
    if (tel_call(bus, TEL_PLUGINS, "GetDeviceConnection", &m) < 0)
        return -1;
    *connected = (int)dbus_u32(&m.body);
    dbus_free(&m);
    if (*connected != 2)
        return 0;
    if (tel_call(bus, TEL_PLUGINS, "GetMacAddress", &m) == 0) {
        const char *a = dbus_string(&m.body);
        if (a && !m.body.bad)
            snprintf(mac, size, "%s", a);
        dbus_free(&m);
    }
    if (tel_call(bus, TEL_CALLS, "GetCalls", &m) == 0) {
        struct rd *r = &m.body;
        dbus_align(r, 2);
        if (r->i + 2 <= r->n)
            *busy |= (r->d[r->i] | r->d[r->i + 1] << 8) != 0;  /* q callCount */
        dbus_free(&m);
    } else {
        *busy = 1;  /* not known: as if busy */
    }
    if (tel_call(bus, TEL_CALLS, "GetRingState", &m) == 0) {
        *busy |= dbus_u32(&m.body) != 0;
        dbus_free(&m);
    }
    return 0;
}

/* any Android Auto session (wireless or cable) connecting or connected */
static int aa_session_any(struct dbus_bus *bus)
{
    struct dbus_buffer body = {0};
    dbus_put_string(&body, "");
    struct dbus_message m;
    if (dbus_call(bus, AAP, AAP_PATH, AAP_DEVICE, "getConnectionState", "s", &body, &m) < 0)
        return 1;  /* not known: as if one runs */
    dbus_u32(&m.body);                    /* returnValue */
    dbus_u32(&m.body);                    /* connType */
    int state = (int)dbus_u32(&m.body);   /* 1 connecting, 2 connected, ... */
    dbus_free(&m);
    return state == 1 || state == 2;
}

/* did the Bluetooth service log a phone connecting in the last SECONDS? */
static int phone_attempted(int seconds)
{
    char cmd[200];
    snprintf(cmd, sizeof cmd,
             "journalctl -q --no-pager --since -%ds 2>/dev/null | grep -c 'CONN::BTPhoneConnected' 2>/dev/null",
             seconds);
    FILE *f = popen(cmd, "r");
    if (!f)
        return 0;
    int n = 0;
    if (fscanf(f, "%d", &n) != 1)
        n = 0;
    pclose(f);
    return n > 0;
}

static int any_phone_known(void)
{
    FILE *f = fopen(PHONES_FILE, "r");
    if (!f)
        return 0;
    int c = fgetc(f);
    fclose(f);
    return c != EOF;
}

static int phone_known(const char *mac)
{
    char line[64];
    FILE *f = fopen(PHONES_FILE, "r");
    if (!f)
        return 0;
    int found = 0;
    while (!found && fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        found = strcmp(line, mac) == 0;
    }
    fclose(f);
    return found;
}

static void phone_remember(const char *mac)
{
    if (!mac[0] || phone_known(mac))
        return;
    FILE *f = fopen(PHONES_FILE, "a");
    if (!f)
        return;
    fprintf(f, "%s\n", mac);
    fclose(f);
    stamp();
    printf("daemon: phone %s remembered as a wireless Android Auto phone\n", mac);
}

/* ---- the Wi-Fi chip reset (RESCUE) ---- */

/* At most once in this many seconds: a reset that doesn't help mustn't turn
 * into a loop that keeps the NAC's Wi-Fi down. */
#define WIFI_RESET_EVERY 600

/* The hotspot didn't start (aawifi-helper.sh ap-on failed all its tries): may
 * the Wi-Fi chip be reset now? Not within WIFI_RESET_EVERY of the last reset,
 * not while a wireless session or any Android Auto session runs, not during a
 * call or while it rings (all as RESCUE's Bluetooth restart). */
static int wifi_reset_allowed(struct dbus_bus *bus, time_t last)
{
    time_t now = time(NULL);
    if (last && now - last < WIFI_RESET_EVERY)
        return 0;
    if (session_running() || aa_session_any(bus))
        return 0;
    int connected = 0, busy = 0;
    char mac[32];
    if (phone_state(bus, &connected, mac, sizeof mac, &busy) < 0 || busy)
        return 0;
    return 1;
}

/* Restart wifi.service: wifimgr goes, the CSR chip is powered off and on
 * (its ExecStopPost), wifimgr comes back. On the bench (2026-12-09) the NAC's
 * Wi-Fi client was back on its network after 8 s and a hotspot start right
 * after worked in 4 s; it got the hotspot out of a state where every
 * BSS-START failed. */
static void reset_wifi(const char *why)
{
    stamp();
    printf("daemon: %s: resetting the Wi-Fi chip (restart of wifi.service)\n", why);
    int rc = system("systemctl restart wifi.service");
    sleep(10);  /* wifimgr up again and the chip ready; the helper's ap-on waits for the rest */
    stamp();
    printf("daemon: Wi-Fi chip reset (%d)\n", rc == -1 ? -1 : WEXITSTATUS(rc));
}

/* The NAC's own Wi-Fi client, checked every CLIENT_CHECK_EVERY s while the
 * daemon has nothing to do (aawifi-helper.sh client-check: 0 on a network or
 * connected now, 1 a saved network in range didn't come online, 2 none in
 * range), not in the first CLIENT_CHECK_AFTER s (connman connecting at boot).
 * After CLIENT_FAILURES failed connects in a row: the chip reset. */
#define CLIENT_CHECK_EVERY 300
#define CLIENT_CHECK_AFTER 180
#define CLIENT_FAILURES 2

struct client_watch {
    time_t started, last_check, last_wifi_reset;
    int failures;
};

/* One step of the client check, when it's due (the caller decides the radio is
 * idle: no hotspot, client not taken off, no session) */
static void client_watch_step(const struct settings *st, struct dbus_bus *bus, struct client_watch *w, time_t now)
{
    if (now - w->started < CLIENT_CHECK_AFTER || now - w->last_check < CLIENT_CHECK_EVERY)
        return;
    w->last_check = now;
    int rc = helper_rc(st, "client-check");
    w->failures = rc == 1 ? w->failures + 1 : 0;
    if (rc == 1) {
        stamp();
        printf("daemon: the NAC's Wi-Fi client isn't on its network (%d in a row)\n", w->failures);
    }
    if (w->failures >= CLIENT_FAILURES && bus->fd >= 0 && wifi_reset_allowed(bus, w->last_wifi_reset)) {
        w->last_wifi_reset = time(NULL);
        reset_wifi("the NAC's Wi-Fi client doesn't get back on its network");
        w->failures = 0;
    }
}

static volatile sig_atomic_t stopping;
static void on_signal(int sig) { (void)sig; stopping = 1; }

/* With wireless Android Auto off (66-aawifi.sh, WIRELESS=0 and RESCUE=1): only
 * the client check of the daemon. The Wi-Fi chip can fail and leave the client
 * off its network for good (bench 2026-12-11: firmware faults in the kernel
 * log, then every join timed out, twice right after the bridge restarted);
 * resetting the chip (wifi.service) brought it back. No hotspot, no Bluetooth
 * rescue: those belong to wireless Android Auto. */
static int run_client_watch(int argc, char **argv)
{
    const char *conf = argc > 2 ? argv[2] : DEFAULT_CONF;
    struct settings st;
    read_settings(conf, &st);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    signal(SIGPIPE, SIG_IGN);
    stamp();
    printf("daemon: client watch: the NAC's Wi-Fi client checked every %d s, the chip reset after %d failed "
           "connects\n", CLIENT_CHECK_EVERY, CLIENT_FAILURES);
    struct dbus_bus bus = {.fd = -1};
    struct client_watch w = {.started = time(NULL)};
    while (!stopping) {
        if (bus.fd < 0 && dbus_open(&bus) < 0) {
            sleep(5);
            continue;
        }
        client_watch_step(&st, &bus, &w, time(NULL));
        sleep(1);
    }
    dbus_close(&bus);
    stamp();
    printf("daemon: client watch stopped\n");
    return 0;
}

static int run_daemon(int argc, char **argv)
{
    const char *conf = argc > 2 ? argv[2] : DEFAULT_CONF;
    struct settings st;
    read_settings(conf, &st);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    signal(SIGPIPE, SIG_IGN);
    stamp();
    printf("daemon: ssid %s, port %d, client off %d, idle %d s\n", st.ssid, st.port, st.client_off, st.idle);

    struct dbus_bus bus = {.fd = -1};
    int ap_on = 0, client_off = 0, last = 0, warned = 0;
    time_t activity = 0;
    FILE *h = fopen(HANDOVER, "r");
    if (h) {
        int a = 0, c = 0;
        if (fscanf(h, "%d %d", &a, &c) == 2) {
            ap_on = a != 0;
            client_off = c != 0;
            activity = time(NULL);
            stamp();
            printf("daemon: took over from the last daemon: hotspot %s, client %s\n", ap_on ? "on" : "off",
                   client_off ? "off" : "as it was");
        }
        fclose(h);
        unlink(HANDOVER);
    }
    /* RESCUE: since when the known phone waits without MIP; once per stretch */
    time_t waiting_since = 0, gone_since = 0, last_check = 0, attempt_since = 0;
    int rescued = 0, first_check = 1;
    time_t last_ap_check = 0;   /* hotspot_up, every 5 s while ap_on */
    /* the client check's state; its last_wifi_reset is also the hotspot's (reset_wifi,
     * at most every WIFI_RESET_EVERY s) */
    struct client_watch watch = {.started = time(NULL)};
    int ap_missing = 0;
    while (!stopping) {
        if (bus.fd < 0 && dbus_open(&bus) < 0) {
            sleep(5);
            continue;
        }
        int status = mip_status(&bus);
        if (status < 0) {
            if (!warned) {
                stamp();
                printf("daemon: no MIP port (Bluetooth patch not active, or Bluetooth restarting); retrying\n");
                warned = 1;
            }
            dbus_close(&bus);
            bus.fd = -1;
            status = 0;  /* the idle clean-up below still runs: Bluetooth may be off for good */
            sleep(9);
        } else if (warned) {
            stamp();
            printf("daemon: MIP port found\n");
            warned = 0;
        }
        int session = session_running();
        time_t now = time(NULL);
        if (status || session)
            activity = now;

        if (status && !last && !session && bus.fd >= 0) {
            stamp();
            printf("daemon: the phone opened MIP\n");
            {
                int c = 0, b = 0;
                char mac[32];
                if (phone_state(&bus, &c, mac, sizeof mac, &b) == 0 && c == 2)
                    phone_remember(mac);
            }
            char key[128], ip[32] = "", bssid[32] = "", pty[64];
            if (read_key(st.key_file, key, sizeof key) < 0) {
                stamp();
                printf("daemon: no key in %s\n", st.key_file);
            } else {
                if (ap_on && !hotspot_up())
                    hotspot_lost(&st, &ap_on, &client_off);
                if (!ap_on) {
                    if (helper(&st, "ap-on") == 0)
                        ap_on = 1;
                    else
                        helper(&st, "ap-off");
                }
                if (!ap_on && st.rescue && wifi_reset_allowed(&bus, watch.last_wifi_reset)) {
                    watch.last_wifi_reset = time(NULL);
                    reset_wifi("the hotspot doesn't start");
                    if (helper(&st, "ap-on") == 0)
                        ap_on = 1;
                    else
                        helper(&st, "ap-off");
                }
                if (ap_on && st.client_off && !client_off && helper(&st, "client-off") == 0)
                    client_off = 1;
                if (ap_on && interface_address("unifi1", ip, sizeof ip) == 0 && mip_pty(&bus, pty, sizeof pty) == 0) {
                    read_line("/sys/class/net/unifi1/address", bssid, sizeof bssid);
                    start_session(&bus);
                    handshake(pty, ip, st.port, st.ssid, key, bssid, 15);
                }
            }
            memset(key, 0, sizeof key);
            activity = time(NULL);
            status = mip_status(&bus);
        }
        last = status > 0;

        if (st.rescue && bus.fd >= 0 && now - last_check >= 5) {
            last_check = now;
            int connected = 0, busy = 0;
            char mac[32];
            if (phone_state(&bus, &connected, mac, sizeof mac, &busy) == 0 && connected == 2 && mac[0]) {
                gone_since = 0;
                attempt_since = 0;
                if (last) {
                    waiting_since = 0;
                    rescued = 0;
                } else if (session || aa_session_any(&bus) || busy || !phone_known(mac)) {
                    waiting_since = 0;
                } else if (!waiting_since) {
                    waiting_since = now;
                } else if (!rescued && now - waiting_since >= st.stuck) {
                    stamp();
                    printf("daemon: phone %s connected for %ld s without opening MIP: restarting Bluetooth\n", mac,
                           (long)(now - waiting_since));
                    int rc = system("systemctl restart bluetooth.service");
                    stamp();
                    printf("daemon: Bluetooth restarted (%d); not again until the phone opens MIP or leaves\n",
                           rc == -1 ? -1 : WEXITSTATUS(rc));
                    rescued = 1;
                    waiting_since = 0;
                }
            } else if (connected != 2) {
                waiting_since = 0;
                /* a phone trying (the service logged it) without getting connected */
                if (last || session) {
                    attempt_since = 0;
                } else if (phone_attempted(first_check ? st.stuck : 10)) {
                    if (!attempt_since)
                        attempt_since = now;
                    gone_since = 0;
                }
                if (attempt_since && !rescued && !last && !session && now - attempt_since >= st.stuck &&
                    any_phone_known() && !aa_session_any(&bus)) {
                    stamp();
                    printf("daemon: a phone has been trying to connect for %ld s without getting connected: "
                           "restarting Bluetooth\n", (long)(now - attempt_since));
                    int rc = system("systemctl restart bluetooth.service");
                    stamp();
                    printf("daemon: Bluetooth restarted (%d); not again until the phone opens MIP or leaves\n",
                           rc == -1 ? -1 : WEXITSTATUS(rc));
                    rescued = 1;
                    attempt_since = 0;
                }
                if (!gone_since)
                    gone_since = now;
                else if (now - gone_since > 300) {
                    attempt_since = 0;
                    rescued = 0;
                }
            }
            first_check = 0;
        }

        /* every 5 s: is the hotspot the daemon thinks is on still there? Twice
         * in a row, so a moment of the driver's doesn't count */
        if (ap_on && now - last_ap_check >= 5) {
            last_ap_check = now;
            ap_missing = hotspot_up() ? 0 : ap_missing + 1;
            if (ap_missing >= 2) {
                hotspot_lost(&st, &ap_on, &client_off);
                ap_missing = 0;
            }
        }

        /* the NAC's own client back on its network (RESCUE), while idle */
        if (st.rescue && !ap_on && !client_off && !session && !last)
            client_watch_step(&st, &bus, &watch, now);

        if (ap_on && !session && !last && now - activity > st.idle) {
            stamp();
            printf("daemon: no phone and no session for %d s: hotspot off\n", st.idle);
            helper(&st, "ap-off");
            ap_on = 0;
            if (client_off) {
                helper(&st, "client-on");
                client_off = 0;
            }
        }
        sleep(1);
    }
    if (ap_on || client_off) {
        /* not cut off under a running session: the next daemon takes it over,
         * or 66-aawifi.sh puts it back when wireless is switched off */
        FILE *f = fopen(HANDOVER ".new", "w");
        if (f) {
            fprintf(f, "%d %d\n", ap_on, client_off);
            fclose(f);
            rename(HANDOVER ".new", HANDOVER);
        }
        stamp();
        printf("daemon: stopping; hotspot %s and client %s left for the next start\n", ap_on ? "on" : "off",
               client_off ? "off" : "as it was");
    }
    stamp();
    printf("daemon: stopped\n");
    return 0;
}

/* ---- the Bluetooth patch ---------------------------------------------------- */

/* patch-spp IN OUT: a copy of libbt-spp.so.1.0 that serves Android Auto's
 * wireless UUID: the fixed SDP record of the (unused) "MIP" port gets the
 * UUID 4de17a00-52cb-11e6-bdf4-0800200c9a66, and port "PSA" becomes "MIP".
 * Only for the libraries in the table below, known by their SHA-256; the copy
 * is only written when its own SHA-256 is right. Another library needs one
 * line more: tools/firmware_tables.py prints it from the firmware's files.
 *
 * The connect gate (not in 42.01): its CSR_BT_SPP_CONNECT_IND handler rejects
 * a port that isn't in spell_selected_ports ("SPP .. is not associated with
 * PCB or SCB, rejecting"), and MIP never is, so the phone's RFCOMM link is
 * refused and no session starts. The handler branches to the accept path only
 * when the flag is set (bne, .. .. .. 1a); forcing that branch (b, ... ea)
 * accepts MIP too. The stock ports keep their old behaviour (the flag is set
 * when they connect, so they take the branch either way). */
struct spp_lib {
    const char *sha256;                  /* the library */
    unsigned uuid_at, name_at, gate_at;  /* places in the file; gate 0: it has none */
    const char *patched;                 /* the copy's SHA-256 */
};
static const struct spp_lib spp_libs[] = {
    /* 42.01.72.32 */
    {"0a18694f26a4e3e40b36da3cb907cbc424de9bfb2f1927b75f9e23199773a8e7", 0x19efe, 0x1d3a8, 0,
     "405630aee9d47b8c4ae0294cb63518e7b09d3626d8fd7696aca14798060f7865"},
    /* 42.03.31.32, 42.03.33.42, 44.02.13.12, 44.02.16.52, 44.07.05.22, 44.07.33.32 */
    {"8003855095e3a8af117b721b7515dfb31b770ec8f5bacc4f36d2dcb4ca17768a", 0x19f1e, 0x1d3c8, 0xe440,
     "f6a3e739b539f749b99570c94cdc6655f65780f3accbc6ee7041e25334beb662"},
    /* 44.06.44.22 */
    {"0b92d3d2dd55d50c474553a18b9d24e7595c296ad53164390ff8b5519a072ece", 0x19f1e, 0x1d3c8, 0xe440,
     "f3b9df95eebeb8c93b16daefeea78640153b6acfc9b3d4c6c1cc3e75ecbe5c72"},
};

static void sha256_text(const unsigned char *d, size_t n, char out[65])
{
    unsigned char digest[32];
    sha256(d, n, digest);
    hex(digest, sizeof digest, out);
}

/* 0; 1: not a library in the table; 3: it went wrong */
static int run_patch_spp(int argc, char **argv)
{
    static const unsigned char old_uuid[16] = {0x3d, 0x92, 0xd6, 0x40, 0xad, 0x7f, 0x11, 0xe0,
                                               0xb7, 0x80, 0x00, 0x02, 0xa5, 0xd5, 0xc5, 0x1b};
    static const unsigned char aa_uuid[16] = {0x4d, 0xe1, 0x7a, 0x00, 0x52, 0xcb, 0x11, 0xe6,
                                              0xbd, 0xf4, 0x08, 0x00, 0x20, 0x0c, 0x9a, 0x66};
    enum { MAX_SIZE = 512 * 1024, BNE = 0x1a, B = 0xea };
    static unsigned char d[MAX_SIZE];
    char sum[65];
    if (argc < 4) {
        fprintf(stderr, "usage: nac-aawifi patch-spp IN OUT\n");
        return 2;
    }
    FILE *f = fopen(argv[2], "rb");
    size_t n = f ? fread(d, 1, sizeof d, f) : 0;
    if (f)
        fclose(f);
    sha256_text(d, n, sum);
    const struct spp_lib *lib = spp_libs, *end = spp_libs + sizeof spp_libs / sizeof spp_libs[0];
    while (lib < end && strcmp(lib->sha256, sum))
        lib++;
    if (lib == end) {
        fprintf(stderr, "patch-spp: %s isn't a library this patch is for (sha256 %s)\n", argv[2], sum);
        return 1;
    }
    if (lib->uuid_at + 16 <= n && lib->name_at + 4 <= n && lib->gate_at + 4 <= n &&
        !memcmp(d + lib->uuid_at, old_uuid, 16) && !memcmp(d + lib->name_at, "PSA", 4) &&
        (!lib->gate_at || d[lib->gate_at + 3] == BNE)) {
        memcpy(d + lib->uuid_at, aa_uuid, 16);
        memcpy(d + lib->name_at, "MIP", 4);
        if (lib->gate_at)
            d[lib->gate_at + 3] = B;
    }
    sha256_text(d, n, sum);
    if (strcmp(lib->patched, sum)) {
        fprintf(stderr, "patch-spp: the patched copy of %s came out wrong\n", argv[2]);
        return 3;
    }
    f = fopen(argv[3], "wb");
    if (!f || fwrite(d, 1, n, f) != n || fclose(f) != 0) {
        fprintf(stderr, "patch-spp: can't write %s\n", argv[3]);
        return 3;
    }
    return 0;
}

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc > 1 && !strcmp(argv[1], "rfcomm"))
        return run_rfcomm(argc, argv);
    if (argc > 1 && !strcmp(argv[1], "listen"))
        return run_listen(argc, argv);
    if (argc > 1 && !strcmp(argv[1], "daemon"))
        return run_daemon(argc, argv);
    if (argc > 1 && !strcmp(argv[1], "client-watch"))
        return run_client_watch(argc, argv);
    if (argc > 1 && !strcmp(argv[1], "patch-spp"))
        return run_patch_spp(argc, argv);
    fprintf(stderr, "usage: nac-aawifi rfcomm TTY IP PORT SSID KEYFILE BSSID [SECONDS]\n"
                    "       nac-aawifi listen PORT [SECONDS]\n"
                    "       nac-aawifi daemon [CONF]\n"
                    "       nac-aawifi client-watch [CONF]\n");
    return 2;
}
