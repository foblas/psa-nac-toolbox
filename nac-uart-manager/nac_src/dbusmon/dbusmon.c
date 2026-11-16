/*
 * nac-dbusmon: print D-Bus signals on the NAC's system bus.
 *
 * The NAC has no dbus-monitor, gdbus or Python, and dbus-send can't
 * listen. This speaks the D-Bus wire protocol itself (no libdbus, so it
 * builds statically like the other programs): connect to the system bus
 * socket, authenticate as root (EXTERNAL), Hello, AddMatch for each rule
 * given, then print every signal with its arguments, one per line.
 *
 *   nac-dbusmon [-t seconds] [match rule ...]
 *   nac-dbusmon "sender='com.contiautomotive.Bluetooth.MgrService'"
 *
 * With no rule: all signals ("type='signal'"). A rule without "type=" gets
 * "type='signal'," put in front. -t: stop after that many seconds.
 * The socket: $DBUS_SYSTEM_BUS_ADDRESS (unix:path=...), else
 * /run/dbus/system_bus_socket.
 */

#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define DEFAULT_SOCKET "/run/dbus/system_bus_socket"

static int bus = -1;
static uint32_t serial = 1;

/* --- output buffer for messages we send --------------------------------- */

struct buf {
    unsigned char d[4096];
    size_t n;
};

static void pad(struct buf *b, size_t a) { while (b->n % a) b->d[b->n++] = 0; }
static void put_u8(struct buf *b, unsigned v) { b->d[b->n++] = (unsigned char)v; }
static void put_u32(struct buf *b, uint32_t v)
{
    pad(b, 4);
    memcpy(b->d + b->n, &v, 4); /* the NAC is little-endian, as the 'l' says */
    b->n += 4;
}
static void put_str(struct buf *b, const char *s)
{
    size_t l = strlen(s);
    put_u32(b, (uint32_t)l);
    memcpy(b->d + b->n, s, l + 1);
    b->n += l + 1;
}
static void put_sig(struct buf *b, const char *s)
{
    size_t l = strlen(s);
    put_u8(b, (unsigned)l);
    memcpy(b->d + b->n, s, l + 1);
    b->n += l + 1;
}
static void field(struct buf *b, unsigned code, const char *type, const char *val)
{
    pad(b, 8);
    put_u8(b, code);
    put_sig(b, type);
    if (type[0] == 'g')
        put_sig(b, val);
    else
        put_str(b, val);
}

static int write_all(const void *p, size_t n)
{
    const char *c = p;
    while (n) {
        ssize_t w = write(bus, c, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        c += w;
        n -= (size_t)w;
    }
    return 0;
}

/* A method call to org.freedesktop.DBus with no body or one string. */
static int call_bus(const char *member, const char *arg)
{
    struct buf body = {.n = 0}, msg = {.n = 0};
    if (arg) put_str(&body, arg);

    put_u8(&msg, 'l');
    put_u8(&msg, 1); /* METHOD_CALL */
    put_u8(&msg, 0);
    put_u8(&msg, 1);
    put_u32(&msg, (uint32_t)body.n);
    put_u32(&msg, serial++);
    put_u32(&msg, 0); /* fields length, filled in below */
    size_t start = msg.n;
    field(&msg, 1, "o", "/org/freedesktop/DBus");
    field(&msg, 2, "s", "org.freedesktop.DBus");
    field(&msg, 3, "s", member);
    field(&msg, 6, "s", "org.freedesktop.DBus");
    if (arg) field(&msg, 8, "g", "s");
    uint32_t flen = (uint32_t)(msg.n - start);
    memcpy(msg.d + 12, &flen, 4);
    pad(&msg, 8);
    if (msg.n + body.n > sizeof msg.d) return -1;
    memcpy(msg.d + msg.n, body.d, body.n);
    msg.n += body.n;
    return write_all(msg.d, msg.n);
}

/* --- reading -------------------------------------------------------------- */

static int read_all(void *p, size_t n)
{
    char *c = p;
    while (n) {
        ssize_t r = read(bus, c, n);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (r == 0) return -1;
        c += r;
        n -= (size_t)r;
    }
    return 0;
}

struct rd {
    const unsigned char *d;
    size_t n, i;
    int bad;
};

static void align(struct rd *r, size_t a)
{
    while (r->i % a) r->i++;
    if (r->i > r->n) r->bad = 1;
}
static uint32_t get_u32(struct rd *r)
{
    uint32_t v = 0;
    align(r, 4);
    if (r->i + 4 > r->n) { r->bad = 1; return 0; }
    memcpy(&v, r->d + r->i, 4);
    r->i += 4;
    return v;
}

/* The end of the single complete type starting at sig. */
static const char *type_end(const char *sig)
{
    if (*sig == 'a') return type_end(sig + 1);
    if (*sig == '(' || *sig == '{') {
        char close = *sig == '(' ? ')' : '}';
        sig++;
        while (*sig && *sig != close) sig = type_end(sig);
        return *sig ? sig + 1 : sig;
    }
    return *sig ? sig + 1 : sig;
}

static size_t type_align(char t)
{
    switch (t) {
    case 'y': case 'g': case 'v': return 1;
    case 'n': case 'q': return 2;
    case 'x': case 't': case 'd': case '(': case '{': return 8;
    default: return 4;
    }
}

static void print_value(struct rd *r, const char *sig, const char *end);

static void print_string(const unsigned char *s, size_t l)
{
    putchar('"');
    for (size_t k = 0; k < l; k++)
        putchar(s[k] >= 32 && s[k] < 127 && s[k] != '"' ? s[k] : '.');
    putchar('"');
}

/* Print one value of the type sig..end. */
static void print_value(struct rd *r, const char *sig, const char *end)
{
    if (r->bad) return;
    char t = *sig;
    align(r, type_align(t));
    if (r->bad) return;
    switch (t) {
    case 'y':
        if (r->i + 1 > r->n) { r->bad = 1; return; }
        printf("%u", r->d[r->i++]);
        break;
    case 'b': printf(get_u32(r) ? "true" : "false"); break;
    case 'n': case 'q': {
        if (r->i + 2 > r->n) { r->bad = 1; return; }
        uint16_t v;
        memcpy(&v, r->d + r->i, 2);
        r->i += 2;
        if (t == 'n')
            printf("%d", (int)(int16_t)v);
        else
            printf("%u", (unsigned)v);
        break;
    }
    case 'i': printf("%d", (int32_t)get_u32(r)); break;
    case 'u': case 'h': printf("%u", get_u32(r)); break;
    case 'x': case 't': case 'd': {
        if (r->i + 8 > r->n) { r->bad = 1; return; }
        uint64_t v;
        memcpy(&v, r->d + r->i, 8);
        r->i += 8;
        if (t == 'd') { double f; memcpy(&f, &v, 8); printf("%g", f); }
        else if (t == 'x') printf("%lld", (long long)v);
        else printf("%llu", (unsigned long long)v);
        break;
    }
    case 's': case 'o': {
        uint32_t l = get_u32(r);
        if (r->bad || r->i + l + 1 > r->n) { r->bad = 1; return; }
        print_string(r->d + r->i, l);
        r->i += l + 1;
        break;
    }
    case 'g': {
        if (r->i + 1 > r->n) { r->bad = 1; return; }
        unsigned l = r->d[r->i++];
        if (r->i + l + 1 > r->n) { r->bad = 1; return; }
        print_string(r->d + r->i, l);
        r->i += l + 1;
        break;
    }
    case 'v': {
        if (r->i + 1 > r->n) { r->bad = 1; return; }
        unsigned l = r->d[r->i++];
        if (r->i + l + 1 > r->n || l > 63) { r->bad = 1; return; }
        char vs[64];
        memcpy(vs, r->d + r->i, l);
        vs[l] = 0;
        r->i += l + 1;
        print_value(r, vs, vs + l);
        break;
    }
    case 'a': {
        uint32_t len = get_u32(r);
        const char *et = sig + 1, *ee = type_end(et);
        align(r, type_align(*et));
        size_t stop = r->i + len;
        if (r->bad || stop > r->n) { r->bad = 1; return; }
        if (*et == 'y') { /* byte arrays: hex, e.g. Bluetooth addresses */
            printf("[");
            for (size_t k = r->i; k < stop; k++) printf("%s%02x", k == r->i ? "" : " ", r->d[k]);
            printf("]");
            r->i = stop;
            break;
        }
        printf("[");
        int first = 1;
        while (r->i < stop && !r->bad) {
            if (!first) printf(", ");
            first = 0;
            print_value(r, et, ee);
        }
        printf("]");
        break;
    }
    case '(': case '{': {
        printf(t == '(' ? "(" : "{");
        const char *p = sig + 1;
        int first = 1;
        while (p < end - 1 && !r->bad) {
            const char *pe = type_end(p);
            if (!first) printf(t == '{' ? ": " : ", ");
            first = 0;
            print_value(r, p, pe);
            p = pe;
        }
        printf(t == '(' ? ")" : "}");
        break;
    }
    default:
        r->bad = 1;
    }
}

static void get_field_string(struct rd *r, char *out, size_t max)
{
    /* the variant: signature byte length, signature, then the value */
    if (r->i + 1 > r->n) { r->bad = 1; return; }
    unsigned sl = r->d[r->i++];
    if (r->i + sl + 1 > r->n) { r->bad = 1; return; }
    char vt = r->d[r->i];
    r->i += sl + 1;
    uint32_t l;
    if (vt == 'g') {
        if (r->i + 1 > r->n) { r->bad = 1; return; }
        l = r->d[r->i++];
    } else if (vt == 's' || vt == 'o') {
        l = get_u32(r);
    } else { /* u (reply serial, unix fds) */
        get_u32(r);
        out[0] = 0;
        return;
    }
    if (r->bad || r->i + l + 1 > r->n) { r->bad = 1; return; }
    size_t c = l < max - 1 ? l : max - 1;
    memcpy(out, r->d + r->i, c);
    out[c] = 0;
    r->i += l + 1;
}

static int read_message(void)
{
    unsigned char head[16];
    if (read_all(head, 16)) return -1;
    if (head[0] != 'l') {
        fprintf(stderr, "big-endian message: not supported\n");
        return -1;
    }
    uint32_t body_len, fields_len;
    memcpy(&body_len, head + 4, 4);
    memcpy(&fields_len, head + 12, 4);
    size_t rest = fields_len + ((8 - (fields_len % 8)) % 8) + body_len;
    if (rest > 4 * 1024 * 1024) return -1;
    unsigned char *m = malloc(16 + rest);
    if (!m) return -1;
    memcpy(m, head, 16);
    if (read_all(m + 16, rest)) { free(m); return -1; }

    struct rd r = {.d = m, .n = 16 + fields_len, .i = 16};
    char path[256] = "", iface[256] = "", member[256] = "", sender[256] = "", sig[256] = "";
    while (r.i < r.n && !r.bad) {
        align(&r, 8);
        if (r.i >= r.n) break;
        unsigned code = r.d[r.i++];
        char *dst = code == 1 ? path : code == 2 ? iface : code == 3 ? member :
                    code == 7 ? sender : code == 8 ? sig : NULL;
        char skip[256];
        get_field_string(&r, dst ? dst : skip, 256);
    }
    if (head[1] == 4 && !r.bad) { /* SIGNAL */
        struct timespec ts;
        clock_gettime(CLOCK_MONOTONIC, &ts);
        printf("[%5ld.%03ld] %s %s %s.%s", (long)ts.tv_sec, ts.tv_nsec / 1000000L,
               sender, path, iface, member);
        size_t body_at = 16 + fields_len + ((8 - (fields_len % 8)) % 8);
        struct rd b = {.d = m + body_at, .n = body_len, .i = 0};
        const char *p = sig;
        while (*p && !b.bad) {
            const char *pe = type_end(p);
            printf(" ");
            print_value(&b, p, pe);
            p = pe;
        }
        if (b.bad) printf(" <can't decode %s>", sig);
        printf("\n");
        fflush(stdout);
    }
    free(m);
    return 0;
}

/* --- setup -------------------------------------------------------------------- */

static int connect_bus(void)
{
    const char *addr = getenv("DBUS_SYSTEM_BUS_ADDRESS");
    const char *path = DEFAULT_SOCKET;
    if (addr && strncmp(addr, "unix:path=", 10) == 0) path = addr + 10;

    struct sockaddr_un sa;
    memset(&sa, 0, sizeof sa);
    sa.sun_family = AF_UNIX;
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", path);
    bus = socket(AF_UNIX, SOCK_STREAM, 0);
    if (bus < 0 || connect(bus, (struct sockaddr *)&sa, sizeof sa) < 0) {
        fprintf(stderr, "can't connect to %s: %s\n", path, strerror(errno));
        return -1;
    }

    char uid[16], hex[40], line[512];
    snprintf(uid, sizeof uid, "%u", (unsigned)getuid());
    for (size_t k = 0; uid[k]; k++) sprintf(hex + 2 * k, "%02x", (unsigned char)uid[k]);
    snprintf(line, sizeof line, "AUTH EXTERNAL %s\r\n", hex);
    if (write_all("", 1) || write_all(line, strlen(line))) return -1;
    size_t n = 0;
    while (n < sizeof line - 1) {
        if (read(bus, line + n, 1) != 1) return -1;
        if (line[n++] == '\n') break;
    }
    line[n] = 0;
    if (strncmp(line, "OK ", 3) != 0) {
        fprintf(stderr, "authentication refused: %s", line);
        return -1;
    }
    return write_all("BEGIN\r\n", 7);
}

int main(int argc, char **argv)
{
    int seconds = 0, first = 1;
    if (argc > 2 && strcmp(argv[1], "-t") == 0) {
        seconds = atoi(argv[2]);
        first = 3;
    }
    if (connect_bus() || call_bus("Hello", NULL)) return 1;

    if (first >= argc) {
        call_bus("AddMatch", "type='signal'");
    } else {
        for (int k = first; k < argc; k++) {
            char rule[1024];
            if (strstr(argv[k], "type="))
                snprintf(rule, sizeof rule, "%s", argv[k]);
            else
                snprintf(rule, sizeof rule, "type='signal',%s", argv[k]);
            call_bus("AddMatch", rule);
        }
    }

    time_t until = seconds ? time(NULL) + seconds : 0;
    for (;;) {
        int wait = -1;
        if (until) {
            time_t left = until - time(NULL);
            if (left <= 0) break;
            wait = (int)left * 1000;
        }
        struct pollfd pf = {.fd = bus, .events = POLLIN};
        int p = poll(&pf, 1, wait);
        if (p < 0 && errno == EINTR) continue;
        if (p <= 0) continue;
        if (read_message()) {
            fprintf(stderr, "bus connection closed\n");
            return 1;
        }
    }
    return 0;
}
