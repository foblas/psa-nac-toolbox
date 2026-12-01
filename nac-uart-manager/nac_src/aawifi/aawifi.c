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
 *
 * Messages on the Bluetooth channel: 2 bytes payload length, 2 bytes message
 * ID (both big-endian), then a protobuf payload. IDs: 1 WifiStartRequest,
 * 2 WifiInfoRequest, 3 WifiInfoResponse, 4 WifiVersionRequest,
 * 5 WifiVersionResponse, 6 WifiConnectStatus, 7 WifiStartResponse. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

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

static int run_rfcomm(int argc, char **argv)
{
    if (argc < 8) {
        fprintf(stderr, "usage: nac-aawifi rfcomm TTY IP PORT SSID KEYFILE BSSID [SECONDS]\n");
        return 2;
    }
    const char *tty = argv[2], *ip = argv[3], *ssid = argv[5], *bssid = argv[7];
    long port = atol(argv[4]);
    int seconds = argc > 8 ? atoi(argv[8]) : 20;
    char key[128] = "";
    FILE *kf = fopen(argv[6], "r");
    if (!kf || !fgets(key, sizeof key, kf)) {
        fprintf(stderr, "can't read the key from %s\n", argv[6]);
        return 1;
    }
    fclose(kf);
    key[strcspn(key, "\r\n")] = 0;

    int fd = open(tty, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) {
        perror(tty);
        return 1;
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
        perror("write");
        return 1;
    }

    time_t deadline = time(NULL) + seconds;
    int answered = 0;
    for (;;) {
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
            /* the key isn't printed: send_message prints the fields, so log a copy without it */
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
                perror("write");
                break;
            }
            answered = 1;
        }
    }
    stamp();
    printf("rfcomm: done (%s)\n", answered ? "WifiInfoResponse sent" : "no WifiInfoRequest");
    close(fd);
    return 0;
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

int main(int argc, char **argv)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc > 1 && !strcmp(argv[1], "rfcomm"))
        return run_rfcomm(argc, argv);
    if (argc > 1 && !strcmp(argv[1], "listen"))
        return run_listen(argc, argv);
    fprintf(stderr, "usage: nac-aawifi rfcomm TTY IP PORT SSID KEYFILE BSSID [SECONDS]\n"
                    "       nac-aawifi listen PORT [SECONDS]\n");
    return 2;
}
