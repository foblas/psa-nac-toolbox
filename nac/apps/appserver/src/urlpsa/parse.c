#include "parse.h"

#define FACTORY_URL "file:///usr/share/brw/local/index.html"
/* What the bridge writes (its docs/WEBSOCKET-APP.md, "NAC start page"):
 *   Direct: data:text/html,<body onclick=new(WebSocket)('ws://0x<8 hex>')...
 *   loader: data:text/html,<body onload=H='0x<8 hex>';eval(System.Settings.Value('L'))>
 * An older loader bootstrap carried a port and path: H='0xc0a86403:80/a/'. */
#define DIRECT_MARK "('ws://0x"
#define LOADER_MARK "H='0x"
#define LOADER_TAIL "eval(System.Settings.Value('L'))"

static int starts(const char *s, const char *prefix)
{
    while (*prefix)
        if (*s++ != *prefix++)
            return 0;
    return 1;
}

static const char *find(const char *s, const char *needle)
{
    for (; *s; s++)
        if (starts(s, needle))
            return s;
    return 0;
}

static int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Eight hex digits and an optional :port; the position after them, or 0. */
static const char *host_at(const char *p, unsigned *ip, unsigned *port)
{
    unsigned v = 0;
    for (int i = 0; i < 8; i++) {
        int h = hexval(p[i]);
        if (h < 0)
            return 0;
        v = v << 4 | (unsigned)h;
    }
    p += 8;
    if (hexval(*p) >= 0)
        return 0;  /* more than eight digits */
    *ip = v;
    *port = 0;
    if (*p == ':') {
        unsigned n = 0;
        int digits = 0;
        for (p++; *p >= '0' && *p <= '9' && digits < 6; p++, digits++)
            n = n * 10 + (unsigned)(*p - '0');
        if (digits == 0 || n == 0 || n > 65535)
            return 0;
        *port = n;
    }
    return p;
}

void urlpsa_parse(const unsigned char *raw, int len, struct urlpsa *out)
{
    int n = len < (int)sizeof out->url - 1 ? len : (int)sizeof out->url - 1;
    while (n > 0 && (raw[n - 1] == ' ' || raw[n - 1] == '\0'))
        n--;
    for (int i = 0; i < n; i++)
        out->url[i] = (raw[i] >= 32 && raw[i] < 127) ? (char)raw[i] : '?';
    out->url[n] = '\0';
    out->ip = out->port = 0;
    out->kind = URLPSA_OTHER;

    const char *u = out->url, *m;
    if (starts(u, FACTORY_URL) && u[sizeof FACTORY_URL - 1] == '\0') {
        out->kind = URLPSA_FACTORY;
    } else if (starts(u, "data:text/html,") && (m = find(u, LOADER_MARK)) && find(u, LOADER_TAIL)) {
        const char *end = host_at(m + sizeof LOADER_MARK - 1, &out->ip, &out->port);
        if (end && (*end == '\'' || *end == '/'))
            out->kind = URLPSA_LOADER;
        else
            out->ip = out->port = 0;
    } else if (starts(u, "data:text/html,") && (m = find(u, DIRECT_MARK))) {
        const char *end = host_at(m + sizeof DIRECT_MARK - 1, &out->ip, &out->port);
        if (end && (*end == '\'' || *end == '/'))
            out->kind = URLPSA_BRIDGE;
        else
            out->ip = out->port = 0;
    }
}

const char *urlpsa_kind_name(enum urlpsa_kind kind)
{
    switch (kind) {
    case URLPSA_FACTORY: return "factory";
    case URLPSA_BRIDGE: return "bridge";
    case URLPSA_LOADER: return "loader";
    default: return "other";
    }
}
