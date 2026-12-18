#define _GNU_SOURCE
#include "fetch.h"

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <time.h>
#include <dirent.h>
#include <sys/stat.h>
#include <unistd.h>

#include "hash.h"

#define CONNECT_MS 5000
#define IO_MS 15000
#define MAX_ENVELOPE (16 * 1024 * 1024)
#define MAX_BOOTLOADER (1024 * 1024)

static void fail(struct fetch_result *r, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(r->error, sizeof r->error, fmt, ap);
    va_end(ap);
}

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

static int read_some(struct wsc *c)
{
    if (c->used == c->have)
        c->used = c->have = 0;
    if (c->have == sizeof c->buf) {
        memmove(c->buf, c->buf + c->used, c->have - c->used);
        c->have -= c->used;
        c->used = 0;
    }
    for (;;) {
        ssize_t n = recv(c->fd, c->buf + c->have, sizeof c->buf - c->have, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        c->have += (size_t)n;
        return 0;
    }
}

int wsc_read_exact(struct wsc *c, void *out, size_t len)
{
    char *p = out;
    while (len > 0) {
        if (c->used == c->have && read_some(c) < 0)
            return -1;
        size_t take = c->have - c->used < len ? c->have - c->used : len;
        memcpy(p, c->buf + c->used, take);
        c->used += take;
        p += take;
        len -= take;
    }
    return 0;
}

/* Client frames are masked (RFC 6455); the mask needn't be secret here. */
int wsc_send(int fd, int b0, const void *data, size_t len)
{
    uint8_t head[14];
    size_t n = 0;
    static uint32_t seed;
    uint32_t m = (seed += 2654435761u) ^ (uint32_t)time(NULL);
    head[n++] = (uint8_t)b0;
    if (len < 126) {
        head[n++] = (uint8_t)(0x80 | len);
    } else if (len < 65536) {
        head[n++] = 0x80 | 126;
        head[n++] = (uint8_t)(len >> 8);
        head[n++] = (uint8_t)len;
    } else {
        head[n++] = 0x80 | 127;
        for (int i = 7; i >= 0; i--)
            head[n++] = (uint8_t)((uint64_t)len >> (8 * i));
    }
    for (int i = 0; i < 4; i++)
        head[n++] = (uint8_t)(m >> (8 * i));
    const uint8_t *mask = head + n - 4;
    if (send_all(fd, head, n) < 0)
        return -1;
    uint8_t body[1024];
    for (size_t at = 0; at < len; at += sizeof body) {
        size_t k = len - at < sizeof body ? len - at : sizeof body;
        for (size_t i = 0; i < k; i++)
            body[i] = ((const uint8_t *)data)[at + i] ^ mask[(at + i) & 3];
        if (send_all(fd, body, k) < 0)
            return -1;
    }
    return 0;
}

int wsc_connect(struct wsc *c, const char *host, int port, const char *path, int connect_ms,
                char *err, size_t errcap)
{
    memset(c, 0, sizeof *c);
    c->fd = -1;
    struct sockaddr_in sin;
    memset(&sin, 0, sizeof sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons((uint16_t)port);
    if (inet_pton(AF_INET, host, &sin.sin_addr) != 1) {
        snprintf(err, errcap, "not an IPv4 address: %s", host);
        return -1;
    }
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        snprintf(err, errcap, "socket: %s", strerror(errno));
        return -1;
    }
    int flags = fcntl(fd, F_GETFL);
    fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    int rc = connect(fd, (struct sockaddr *)&sin, sizeof sin);
    if (rc < 0 && errno == EINPROGRESS) {
        struct pollfd p = {fd, POLLOUT, 0};
        int e = 0;
        socklen_t len = sizeof e;
        if (poll(&p, 1, connect_ms) == 1 && getsockopt(fd, SOL_SOCKET, SO_ERROR, &e, &len) == 0 && e == 0)
            rc = 0;
        else
            errno = e ? e : ETIMEDOUT;
    }
    if (rc < 0) {
        snprintf(err, errcap, "can't connect to %s:%d: %s", host, port, strerror(errno));
        close(fd);
        return -1;
    }
    fcntl(fd, F_SETFL, flags);
    struct timeval tv = {IO_MS / 1000, 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    c->fd = fd;

    uint8_t nonce[16];
    for (int i = 0; i < 16; i++)
        nonce[i] = (uint8_t)(rand() >> 7);
    char key[32], req[1300];
    base64(nonce, sizeof nonce, key);
    int n = snprintf(req, sizeof req,
                     "GET %.1024s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nOrigin: null\r\n"
                     /* The bridge learns the NAC's address from this for its /nac link to the NAC page. */
                     "User-Agent: nac-appserver\r\n\r\n",
                     path, host, port, key);
    if (send_all(fd, req, (size_t)n) < 0) {
        snprintf(err, errcap, "%s: sending the request failed", path);
        return -1;
    }
    for (;;) {
        if (read_some(c) < 0) {
            snprintf(err, errcap, "%s: no handshake reply", path);
            return -1;
        }
        char *end = memmem(c->buf, c->have, "\r\n\r\n", 4);
        if (end) {
            if (c->have < 13 || memcmp(c->buf + 8, " 101", 4) != 0) {
                char *eol = memchr(c->buf, '\r', c->have);
                snprintf(err, errcap, "%s: refused: %.*s", path, (int)(eol ? eol - c->buf : 40), c->buf);
                return -1;
            }
            c->used = (size_t)(end + 4 - c->buf);
            return 0;
        }
        if (c->have == sizeof c->buf) {
            snprintf(err, errcap, "%s: handshake reply too long", path);
            return -1;
        }
    }
}

void wsc_close(struct wsc *c)
{
    if (c->fd >= 0) {
        uint8_t code[2] = {0x03, 0xE8};
        wsc_send(c->fd, 0x88, code, 2);
        close(c->fd);
        c->fd = -1;
    }
}

static int connect_to(const char *host, int port, const char *path, struct wsc *c, struct fetch_result *r)
{
    return wsc_connect(c, host, port, path, CONNECT_MS, r->error, sizeof r->error);
}
/*
 * The next message (continuation frames joined) appended to *out (grown with
 * realloc up to max). Returns its length, 0 for a close, -1 on an error.
 */
long wsc_read_message(struct wsc *c, char **out, size_t *len, size_t max)
{
    size_t start = *len;
    for (;;) {
        uint8_t h[2];
        if (wsc_read_exact(c, h, 2) < 0)
            return -1;
        int opcode = h[0] & 0x0F, fin = h[0] & 0x80;
        uint64_t n = h[1] & 0x7F;
        if (n == 126 || n == 127) {
            uint8_t ext[8];
            int k = n == 126 ? 2 : 8;
            if (wsc_read_exact(c, ext, (size_t)k) < 0)
                return -1;
            n = 0;
            for (int i = 0; i < k; i++)
                n = n << 8 | ext[i];
        }
        uint8_t mask[4] = {0, 0, 0, 0};
        if ((h[1] & 0x80) && wsc_read_exact(c, mask, 4) < 0)
            return -1;
        if (opcode == 0x8 || opcode == 0x9 || opcode == 0xA) {
            uint8_t ctl[125];
            if (n > sizeof ctl || wsc_read_exact(c, ctl, (size_t)n) < 0)
                return -1;
            if (opcode == 0x8)
                return 0;
            if (opcode == 0x9)
                wsc_send(c->fd, 0x8A, ctl, (size_t)n);
            continue;
        }
        if (*len + n > max)
            return -1;
        char *grown = realloc(*out, *len + (size_t)n + 1);
        if (!grown)
            return -1;
        *out = grown;
        if (wsc_read_exact(c, *out + *len, (size_t)n) < 0)
            return -1;
        for (uint64_t i = 0; i < n; i++)
            (*out)[*len + i] ^= mask[i & 3];
        *len += (size_t)n;
        (*out)[*len] = '\0';
        if (fin)
            return (long)(*len - start);
    }
}

static void finish(struct wsc *c)
{
    wsc_close(c);
}

/* A number or a string field of a flat JSON object (enough for the metadata). */
static const char *json_field(const char *json, const char *name)
{
    char key[40];
    snprintf(key, sizeof key, "\"%s\":", name);
    const char *p = strstr(json, key);
    if (!p)
        return NULL;
    p += strlen(key);
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')
        p++;
    return p;
}

static int write_file(const char *www, const char *name, const char *data, size_t len)
{
    char tmp[512], path[512];
    snprintf(tmp, sizeof tmp, "%s/%s.new", www, name);
    snprintf(path, sizeof path, "%s/%s", www, name);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0)
        return -1;
    int ok = write(fd, data, len) == (ssize_t)len && fsync(fd) == 0;
    ok = close(fd) == 0 && ok;
    if (!ok || rename(tmp, path) != 0) {
        unlink(tmp);
        return -1;
    }
    return 0;
}

/* --- a broken download is kept and continued ---------------------------------
 *
 * The complete messages of a download that broke off are kept as
 * app-bundle.<bundleId>.part (never served: the service serves only the
 * complete files). The next download asks the bridge to continue from there
 * (offset + bundleId, as the browser resumes); the bridge answers with
 * offset 0 when its app has changed meanwhile, and the part is dropped. */

#define PART_PREFIX "app-bundle."
#define PART_SUFFIX ".part"

static int is_hex_id(const char *s, size_t n)
{
    if (n != 32)
        return 0;
    for (size_t i = 0; i < n; i++)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f')))
            return 0;
    return 1;
}

/* Deletes every kept part except the one for keep_id ("" or NULL: all). */
static void drop_parts(const char *www, const char *keep_id)
{
    DIR *d = opendir(www);
    if (!d)
        return;
    struct dirent *e;
    while ((e = readdir(d))) {
        size_t n = strlen(e->d_name), pre = strlen(PART_PREFIX), suf = strlen(PART_SUFFIX);
        if (n <= pre + suf || strncmp(e->d_name, PART_PREFIX, pre) != 0 ||
            strcmp(e->d_name + n - suf, PART_SUFFIX) != 0)
            continue;
        if (keep_id && *keep_id && n == pre + 32 + suf && strncmp(e->d_name + pre, keep_id, 32) == 0)
            continue;
        char path[600];
        snprintf(path, sizeof path, "%s/%s", www, e->d_name);
        unlink(path);
    }
    closedir(d);
}

/* The kept part (malloc'd) and its bundle ID, or NULL. */
static char *load_part(const char *www, char id[33], size_t *len)
{
    DIR *d = opendir(www);
    char *data = NULL;
    *len = 0;
    id[0] = '\0';
    if (!d)
        return NULL;
    struct dirent *e;
    while (!data && (e = readdir(d))) {
        size_t n = strlen(e->d_name), pre = strlen(PART_PREFIX), suf = strlen(PART_SUFFIX);
        if (n != pre + 32 + suf || strncmp(e->d_name, PART_PREFIX, pre) != 0 ||
            strcmp(e->d_name + n - suf, PART_SUFFIX) != 0 || !is_hex_id(e->d_name + pre, 32))
            continue;
        char path[600];
        snprintf(path, sizeof path, "%s/%s", www, e->d_name);
        FILE *f = fopen(path, "rb");
        if (!f)
            continue;
        struct stat st;
        if (fstat(fileno(f), &st) == 0 && st.st_size > 0 && st.st_size <= MAX_ENVELOPE) {
            data = malloc((size_t)st.st_size + 1);
            if (data && fread(data, 1, (size_t)st.st_size, f) == (size_t)st.st_size) {
                *len = (size_t)st.st_size;
                memcpy(id, e->d_name + pre, 32);
                id[32] = '\0';
            } else {
                free(data);
                data = NULL;
            }
        }
        fclose(f);
    }
    closedir(d);
    return data;
}

static void save_part(const char *www, const char *id, const char *data, size_t len)
{
    char name[64];
    snprintf(name, sizeof name, PART_PREFIX "%.32s" PART_SUFFIX, id);
    drop_parts(www, id);
    if (len > 0)
        write_file(www, name, data, len);
}

int fetch_app(const char *host, int port, const char *www, const char *current_id, struct fetch_result *r)
{
    memset(r, 0, sizeof *r);
    struct wsc c;
    char *meta = NULL, *bundle = NULL, *boot = NULL;
    size_t meta_len = 0, bundle_len = 0, boot_len = 0, complete = 0;
    int result = -1;

    char part_id[33], path[160];
    size_t part_len;
    char *part = load_part(www, part_id, &part_len);
    if (part)
        snprintf(path, sizeof path, "/?resource=app-bundle&transfer=chunks-v1&offset=%zu&bundleId=%s",
                 part_len, part_id);
    else
        snprintf(path, sizeof path, "/?resource=app-bundle&transfer=chunks-v1");
    memset(&c, 0, sizeof c);
    c.fd = -1;
    if (connect_to(host, port, path, &c, r) < 0)
        goto out;
    if (wsc_read_message(&c, &meta, &meta_len, 4096) <= 0) {
        fail(r, "no transfer metadata from %s", host);
        goto out;
    }
    const char *ok = json_field(meta, "ok"), *total = json_field(meta, "totalBytes");
    const char *id = json_field(meta, "bundleId"), *off = json_field(meta, "offset");
    if (!ok || strncmp(ok, "true", 4) != 0 || !total) {
        fail(r, "unexpected transfer metadata: %.120s", meta);
        goto out;
    }
    char *end;
    unsigned long expected = strtoul(total, &end, 10);
    if (end == total || expected == 0 || expected > MAX_ENVELOPE) {
        fail(r, "bad totalBytes in %.120s", meta);
        goto out;
    }
    unsigned long offset = off ? strtoul(off, NULL, 10) : 0;
    if (id && *id == '"') {
        size_t n = strcspn(id + 1, "\"");
        if (n > 32)
            n = 32;
        memcpy(r->id, id + 1, n);
        r->id[n] = '\0';
    }
    r->size = expected;
    if (r->id[0] && current_id && strcmp(r->id, current_id) == 0) {
        drop_parts(www, NULL);
        result = 0;  /* the same app as ours */
        goto out;
    }
    if (offset > 0) {
        /* The bridge continues our part only for the same bundle, from where it ends. */
        if (!part || offset != part_len || strcmp(r->id, part_id) != 0 || offset >= expected) {
            fail(r, "the bridge offered to continue at %lu, but we hold %zu bytes of %s", offset, part_len,
                 part ? part_id : "nothing");
            drop_parts(www, NULL);
            goto out;
        }
        bundle = part;
        part = NULL;
        bundle_len = complete = part_len;
        r->resumed = part_len;
    } else {
        drop_parts(www, NULL);  /* another app, or we had nothing */
    }
    for (;;) {
        long n = wsc_read_message(&c, &bundle, &bundle_len, expected);
        if (n == 0)
            break;
        if (n < 0) {
            fail(r, "the app transfer broke off at %zu of %lu bytes", complete, expected);
            if (r->id[0])
                save_part(www, r->id, bundle, complete);
            goto out;
        }
        complete = bundle_len;
    }
    finish(&c);
    if (bundle_len != expected) {
        fail(r, "got %zu bytes of the app, the bridge announced %lu", bundle_len, expected);
        if (r->id[0] && bundle_len < expected)
            save_part(www, r->id, bundle, bundle_len);
        goto out;
    }
    uint8_t digest[32];
    char got[33];
    sha256(bundle, bundle_len, digest);
    hex(digest, 16, got);
    if (r->id[0] && strcmp(got, r->id) != 0) {
        fail(r, "the app's bundle ID is %s, the bridge announced %s", got, r->id);
        drop_parts(www, NULL);
        goto out;
    }
    memcpy(r->id, got, sizeof got);

    if (connect_to(host, port, "/", &c, r) < 0)
        goto out;
    if (wsc_read_message(&c, &boot, &boot_len, MAX_BOOTLOADER) <= 0) {
        fail(r, "no bootloader from %s", host);
        goto out;
    }
    finish(&c);
    /* The bundle last: a request sees the new ID only once both files are in place. */
    if (write_file(www, "bootloader.js", boot, boot_len) < 0 ||
        write_file(www, "app-bundle.json", bundle, bundle_len) < 0) {
        fail(r, "can't write to %s: %s", www, strerror(errno));
        goto out;
    }
    drop_parts(www, NULL);
    r->changed = 1;
    result = 0;
out:
    finish(&c);
    free(part);
    free(meta);
    free(bundle);
    free(boot);
    return result;
}