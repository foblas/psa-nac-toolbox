/*
 * nac-urlpsa: prints the NAC's start page (coding value URL_PSA, zone 0x110
 * bytes 100-199) and the bridge it points at. Read-only.
 *
 *   URLPSA_KIND=loader          factory | bridge (Direct page) | loader | other
 *   URLPSA_HOST=192.168.100.15  the bridge's address, when the URL has one
 *   URLPSA_PORT=80              only when the URL names a port
 *   URLPSA_URL=data:text/html,...
 * or URLPSA_ERROR=... (exit 1).
 *
 * The value lives in the NAC's "secure" persistence store (owner
 * ovip-core-ssw-diag-calibration), reachable only through the NAC's own
 * persistence client library: pclInitLibrary under an application name that
 * has a resource table (the browser's works), then pclKeyReadData on the
 * public database. That library is dynamically linked, so unlike the other
 * programs here nac-urlpsa is too, against the NAC's libraries at run time.
 * The build machine's libc is far newer than the NAC's 2.18, so this program
 * uses no libc at all: its own _start, write and exit system calls.
 *
 * The caller must set DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket
 * (the library registers with the persistence admin service over D-Bus; an SSH
 * shell doesn't have it, and pclInitLibrary then fails with -36).
 *
 * Usage: nac-urlpsa [-a application-name] [-V]
 * See docs/research/SELF_TELECODING.md (how URL_PSA was found) and
 * docs/development/WEBAPP_ROADMAP.md.
 */
#include "parse.h"

#ifndef VERSION
#define VERSION "dev"
#endif

#define DEFAULT_APP "ovip-sys-brw-webbrowser"
#define KEY "ERG_OVIP_URL_PSA"
#define LDBID_PUBLIC 0
#define SHUTDOWN_NONE 0

int pclInitLibrary(const char *appname, int shutdownMode);
int pclDeinitLibrary(void);
int pclKeyReadData(unsigned int ldbid, const char *resource_id, unsigned int user_no, unsigned int seat_no,
                   unsigned char *buffer, int buffer_size);

/* --- no libc: system calls (ARM EABI) ----------------------------------------- */

static long sys3(long nr, long a, long b, long c)
{
    register long r0 __asm__("r0") = a;
    register long r1 __asm__("r1") = b;
    register long r2 __asm__("r2") = c;
    register long r7 __asm__("r7") = nr;
    __asm__ volatile("svc #0" : "+r"(r0) : "r"(r1), "r"(r2), "r"(r7) : "memory");
    return r0;
}

static void out(const char *s)
{
    long n = 0;
    while (s[n])
        n++;
    sys3(4 /* write */, 1, (long)s, n);
}

static __attribute__((noreturn)) void quit(int code)
{
    for (;;)
        sys3(248 /* exit_group */, code, 0, 0);
}

/* gcc may turn loops into these calls. */
void *memset(void *d, int c, unsigned long n)
{
    unsigned char *p = d;
    while (n--)
        *p++ = (unsigned char)c;
    return d;
}

void *memcpy(void *d, const void *s, unsigned long n)
{
    unsigned char *p = d;
    const unsigned char *q = s;
    while (n--)
        *p++ = *q++;
    return d;
}

static char *put_uint(char *p, unsigned v)
{
    char tmp[12];
    int n = 0;
    do {
        tmp[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n)
        *p++ = tmp[--n];
    *p = '\0';
    return p;
}

static void line(const char *name, const char *value)
{
    out(name);
    out(value);
    out("\n");
}

static void line_int(const char *name, int v)
{
    char buf[16], *p = buf;
    if (v < 0) {
        *p++ = '-';
        v = -v;
    }
    put_uint(p, (unsigned)v);
    line(name, buf);
}

static int streq(const char *a, const char *b)
{
    while (*a && *a == *b)
        a++, b++;
    return *a == *b;
}

/* --- main --------------------------------------------------------------------- */

int urlpsa_main(int argc, char **argv);

__asm__(".text\n.global _start\n.type _start,%function\n_start:\n"
        "  mov fp, #0\n  mov lr, #0\n  ldr r0, [sp]\n  add r1, sp, #4\n"
        "  bic sp, sp, #7\n  bl urlpsa_main\n  mov r7, #248\n  svc #0\n");

int urlpsa_main(int argc, char **argv)
{
    const char *app = DEFAULT_APP;
    for (int i = 1; i < argc; i++) {
        if (streq(argv[i], "-V")) {
            out("nac-urlpsa " VERSION "\n");
            quit(0);
        } else if (streq(argv[i], "-a") && i + 1 < argc) {
            app = argv[++i];
        } else {
            out("usage: nac-urlpsa [-a application-name] [-V]\n");
            quit(2);
        }
    }

    int r = pclInitLibrary(app, SHUTDOWN_NONE);
    if (r < 0) {
        line_int("URLPSA_ERROR=pclInitLibrary failed: ", r);
        if (r == -36)
            out("URLPSA_HINT=set DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/dbus/system_bus_socket\n");
        quit(1);
    }
    unsigned char raw[128];
    memset(raw, 0, sizeof raw);
    int n = pclKeyReadData(LDBID_PUBLIC, KEY, 0, 0, raw, sizeof raw);
    pclDeinitLibrary();
    if (n <= 0) {
        line_int("URLPSA_ERROR=pclKeyReadData failed: ", n);
        quit(1);
    }

    struct urlpsa u;
    urlpsa_parse(raw, n, &u);
    line("URLPSA_KIND=", urlpsa_kind_name(u.kind));
    if (u.ip) {
        char host[16], *p = host;
        for (int i = 3; i >= 0; i--) {
            p = put_uint(p, (u.ip >> (8 * i)) & 0xFF);
            if (i)
                *p++ = '.';
        }
        line("URLPSA_HOST=", host);
    }
    if (u.port)
        line_int("URLPSA_PORT=", (int)u.port);
    line("URLPSA_URL=", u.url);
    quit(0);
}
