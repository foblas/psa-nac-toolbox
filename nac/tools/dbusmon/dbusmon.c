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

#include "../../common/wire.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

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
    dbus_align(r, type_align(t));
    if (r->bad) return;
    switch (t) {
    case 'y':
        if (r->i + 1 > r->n) { r->bad = 1; return; }
        printf("%u", r->d[r->i++]);
        break;
    case 'b': printf(dbus_u32(r) ? "true" : "false"); break;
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
    case 'i': printf("%d", (int32_t)dbus_u32(r)); break;
    case 'u': case 'h': printf("%u", dbus_u32(r)); break;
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
        uint32_t l = dbus_u32(r);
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
        uint32_t len = dbus_u32(r);
        const char *et = sig + 1, *ee = type_end(et);
        dbus_align(r, type_align(*et));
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


static void print_signal(struct dbus_message *message)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    printf("[%5ld.%03ld] %s %s %s.%s", (long)ts.tv_sec, ts.tv_nsec / 1000000L,
           message->sender, message->path, message->interface, message->member);
    struct rd body = message->body;
    const char *p = message->signature;
    while (*p && !body.bad) {
        const char *end = type_end(p);
        printf(" ");
        print_value(&body, p, end);
        p = end;
    }
    if (body.bad)
        printf(" <can't decode %s>", message->signature);
    printf("\n");
    fflush(stdout);
}

int main(int argc, char **argv)
{
    int seconds = 0, first = 1;
    if (argc > 2 && strcmp(argv[1], "-t") == 0) {
        seconds = atoi(argv[2]);
        first = 3;
    }
    struct dbus_bus bus;
    if (dbus_open(&bus) < 0) {
        fprintf(stderr, "can't connect to the D-Bus system socket\n");
        return 1;
    }
    if (first >= argc) {
        if (dbus_add_match(&bus, "type='signal'") < 0)
            goto failed;
    } else {
        for (int k = first; k < argc; k++) {
            char rule[1024];
            if (strstr(argv[k], "type="))
                snprintf(rule, sizeof rule, "%s", argv[k]);
            else
                snprintf(rule, sizeof rule, "type='signal',%s", argv[k]);
            if (dbus_add_match(&bus, rule) < 0)
                goto failed;
        }
    }

    time_t until = seconds ? time(NULL) + seconds : 0;
    while (!until || time(NULL) < until) {
        struct dbus_message message;
        int status = dbus_read(&bus, &message, 1000);
        if (status < 0)
            goto failed;
        if (status == 1) {
            if (message.type == 4)
                print_signal(&message);
            dbus_free(&message);
        }
    }
    dbus_close(&bus);
    return 0;

failed:
    fprintf(stderr, "D-Bus subscription or connection failed\n");
    dbus_close(&bus);
    return 1;
}
