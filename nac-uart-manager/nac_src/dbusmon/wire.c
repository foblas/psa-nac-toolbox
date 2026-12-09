#define _GNU_SOURCE
#include "wire.h"

#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

static long long milliseconds(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void append(struct dbus_buffer *b, const void *data, size_t count)
{
    if (count > sizeof b->data - b->size) {
        b->bad = 1;
        return;
    }
    if (count)
        memcpy(b->data + b->size, data, count);
    b->size += count;
}

static void pad(struct dbus_buffer *b, size_t alignment)
{
    const unsigned char zero[8] = {0};
    append(b, zero, (alignment - b->size % alignment) % alignment);
}

void dbus_pad(struct dbus_buffer *b, size_t alignment)
{
    pad(b, alignment);
}

void dbus_set_u32(struct dbus_buffer *b, size_t offset, uint32_t value)
{
    if (offset + 4 <= b->size)
        memcpy(b->data + offset, &value, 4);
}

void dbus_put_u32(struct dbus_buffer *b, uint32_t value)
{
    pad(b, 4);
    append(b, &value, 4);
}

void dbus_put_string(struct dbus_buffer *b, const char *value)
{
    size_t length = strlen(value);
    dbus_put_u32(b, (uint32_t)length);
    append(b, value, length + 1);
}

void dbus_put_bytes(struct dbus_buffer *b, const unsigned char *value, size_t count)
{
    dbus_put_u32(b, (uint32_t)count);
    append(b, value, count);
}

static void signature(struct dbus_buffer *b, const char *value)
{
    unsigned char size = (unsigned char)strlen(value);
    append(b, &size, 1);
    append(b, value, (size_t)size + 1);
}

static void field(struct dbus_buffer *b, unsigned char code, const char *type, const char *value)
{
    pad(b, 8);
    append(b, &code, 1);
    signature(b, type);
    if (*type == 'g')
        signature(b, value);
    else
        dbus_put_string(b, value);
}

static int send_all(int fd, const void *data, size_t count)
{
    const unsigned char *bytes = data;
    while (count) {
        ssize_t n = send(fd, bytes, count, MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        bytes += n;
        count -= (size_t)n;
    }
    return 0;
}

static int read_all(int fd, void *data, size_t count, long long deadline)
{
    unsigned char *bytes = data;
    size_t received = 0;
    while (received < count) {
        long long left = deadline - milliseconds();
        if (left < 0)
            left = 0;
        struct pollfd p = {.fd = fd, .events = POLLIN};
        int ready = poll(&p, 1, (int)left);
        if (ready < 0 && errno == EINTR)
            continue;
        if (ready == 0)
            return received == 0 ? 0 : -1;
        if (ready < 0 || !(p.revents & POLLIN))
            return -1;
        ssize_t n = read(fd, bytes + received, count - received);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        received += (size_t)n;
    }
    return 1;
}

void dbus_align(struct rd *r, size_t alignment)
{
    r->i += (alignment - r->i % alignment) % alignment;
    if (r->i > r->n)
        r->bad = 1;
}

static const unsigned char *take(struct rd *r, size_t count)
{
    if (r->bad || count > r->n - r->i) {
        r->bad = 1;
        return NULL;
    }
    const unsigned char *start = r->d + r->i;
    r->i += count;
    return start;
}

uint32_t dbus_u32(struct rd *r)
{
    uint32_t value = 0;
    dbus_align(r, 4);
    const unsigned char *bytes = take(r, 4);
    if (bytes)
        memcpy(&value, bytes, 4);
    return value;
}

unsigned dbus_byte(struct rd *r)
{
    const unsigned char *byte = take(r, 1);
    return byte ? *byte : 0;
}

const unsigned char *dbus_bytes(struct rd *r, size_t *count)
{
    *count = dbus_u32(r);
    return take(r, *count);
}

static const char *terminated(struct rd *r, size_t count)
{
    const unsigned char *start = take(r, count);
    const unsigned char *end = take(r, 1);
    if (!end || *end != '\0') {
        r->bad = 1;
        return NULL;
    }
    return (const char *)start;
}

const char *dbus_string(struct rd *r)
{
    size_t count = dbus_u32(r);
    return terminated(r, count);
}

struct rd dbus_array(struct rd *r, size_t element_alignment)
{
    size_t count = dbus_u32(r);
    dbus_align(r, element_alignment);
    size_t start = r->i;
    take(r, count);
    return (struct rd){.d = r->d, .i = start, .n = r->i, .bad = r->bad};
}

static void read_fields(struct dbus_message *m, struct rd *r)
{
    while (r->i < r->n && !r->bad) {
        dbus_align(r, 8);
        unsigned code = dbus_byte(r);
        size_t length = dbus_byte(r);
        const char *type = terminated(r, length);
        if (!type || length != 1) {
            r->bad = 1;
            break;
        }
        if (*type == 'u') {
            uint32_t value = dbus_u32(r);
            if (code == 5)
                m->reply_serial = value;
            continue;
        }
        const char *value = NULL;
        if (*type == 'g') {
            size_t size = dbus_byte(r);
            value = terminated(r, size);
        } else if (*type == 's' || *type == 'o') {
            value = dbus_string(r);
        }
        if (!value) {
            r->bad = 1;
            break;
        }
        switch (code) {
        case 1: snprintf(m->path, sizeof m->path, "%s", value); break;
        case 2: snprintf(m->interface, sizeof m->interface, "%s", value); break;
        case 3: snprintf(m->member, sizeof m->member, "%s", value); break;
        case 4: snprintf(m->error, sizeof m->error, "%s", value); break;
        case 7: snprintf(m->sender, sizeof m->sender, "%s", value); break;
        case 8: snprintf(m->signature, sizeof m->signature, "%s", value); break;
        }
    }
}

void dbus_free(struct dbus_message *m)
{
    free(m->data);
    m->data = NULL;
}

int dbus_read(struct dbus_bus *bus, struct dbus_message *m, int timeout_ms)
{
    long long deadline = milliseconds() + timeout_ms;
    unsigned char header[16];
    memset(m, 0, sizeof *m);
    int status = read_all(bus->fd, header, sizeof header, deadline);
    if (status <= 0)
        return status;
    if (header[0] != 'l' || header[3] != 1)
        return -1;
    uint32_t fields, body;
    memcpy(&body, header + 4, 4);
    memcpy(&fields, header + 12, 4);
    if (fields > 4096 || body > 4 * 1024 * 1024)
        return -1;
    size_t offset = ((size_t)fields + 7) & ~(size_t)7;
    m->data = malloc(offset + body + 1);
    if (!m->data)
        return -1;
    if (read_all(bus->fd, m->data, offset + body, deadline) != 1) {
        dbus_free(m);
        return -1;
    }
    m->type = header[1];
    struct rd r = {.d = m->data, .n = fields};
    read_fields(m, &r);
    if (r.bad) {
        dbus_free(m);
        return -1;
    }
    m->body = (struct rd){.d = m->data + offset, .n = body};
    return 1;
}

#define WHY(...) do { if (why) snprintf(why, why_size, __VA_ARGS__); } while (0)

int dbus_call_why(struct dbus_bus *bus, const char *destination, const char *path,
                  const char *interface, const char *member, const char *sig,
                  const struct dbus_buffer *body, struct dbus_message *reply,
                  char *why, size_t why_size)
{
    struct dbus_buffer request = {0};
    const unsigned char header[] = {'l', 1, 0, 1};
    uint32_t serial = bus->serial++;
    WHY("%s", "");
    if (body && body->bad) {
        WHY("the request body is too large");
        return -1;
    }
    append(&request, header, sizeof header);
    dbus_put_u32(&request, body ? (uint32_t)body->size : 0);
    dbus_put_u32(&request, serial);
    dbus_put_u32(&request, 0);
    field(&request, 1, "o", path);
    field(&request, 2, "s", interface);
    field(&request, 3, "s", member);
    if (destination)  /* none on a peer-to-peer connection */
        field(&request, 6, "s", destination);
    if (sig && *sig)
        field(&request, 8, "g", sig);
    uint32_t fields = (uint32_t)(request.size - 16);
    memcpy(request.data + 12, &fields, 4);
    pad(&request, 8);
    if (body)
        append(&request, body->data, body->size);
    int sent = request.bad ? -1 : send_all(bus->fd, request.data, request.size);
    explicit_bzero(request.data, request.size);
    if (sent < 0) {
        WHY("sending the call failed (the connection is closed)");
        return -1;
    }

    long long deadline = milliseconds() + 3000;
    long long left;
    while ((left = deadline - milliseconds()) > 0) {
        struct dbus_message m;
        int got = dbus_read(bus, &m, (int)left);
        if (got != 1) {
            if (got < 0)
                WHY("the connection closed before a reply");
            break;
        }
        if (m.reply_serial == serial && m.type == 2) {
            if (reply)
                *reply = m;
            else
                dbus_free(&m);
            return 0;
        }
        if (m.type == 3 && m.reply_serial == serial) {
            struct rd b = m.body;
            const char *text = m.signature[0] == 's' ? dbus_string(&b) : NULL;
            WHY("error reply %s%s%s", m.error[0] ? m.error : "(no name)",
                text && !b.bad ? ": " : "", text && !b.bad ? text : "");
            dbus_free(&m);
            return -1;
        }
        dbus_free(&m);
    }
    if (why && !why[0])
        WHY("no reply within 3 s");
    return -1;
}

int dbus_call(struct dbus_bus *bus, const char *destination, const char *path,
              const char *interface, const char *member, const char *sig,
              const struct dbus_buffer *body, struct dbus_message *reply)
{
    return dbus_call_why(bus, destination, path, interface, member, sig, body, reply, NULL, 0);
}

#define BUS_NAME "org.freedesktop.DBus"
#define BUS_PATH "/org/freedesktop/DBus"

int dbus_add_match(struct dbus_bus *bus, const char *rule)
{
    struct dbus_buffer body = {0};
    dbus_put_string(&body, rule);
    return dbus_call(bus, BUS_NAME, BUS_PATH, BUS_NAME, "AddMatch", "s", &body, NULL);
}

void dbus_close(struct dbus_bus *bus)
{
    if (bus->fd >= 0)
        close(bus->fd);
    bus->fd = -1;
}

/* Connects to the socket at path and authenticates (EXTERNAL); on a bus, also Hello. */
static int open_path(struct dbus_bus *bus, const char *path, int hello)
{
    *bus = (struct dbus_bus){.fd = -1, .serial = 1};
    struct sockaddr_un endpoint = {.sun_family = AF_UNIX};
    size_t length = strcspn(path, ",;");
    if (length >= sizeof endpoint.sun_path)
        return -1;
    memcpy(endpoint.sun_path, path, length);
    bus->fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (bus->fd < 0)
        return -1;
    struct timeval timeout = {.tv_sec = 3};
    setsockopt(bus->fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout);
    if (connect(bus->fd, (struct sockaddr *)&endpoint, sizeof endpoint) < 0)
        goto failed;

    char uid[16], hex[32], line[256];
    snprintf(uid, sizeof uid, "%u", (unsigned)getuid());
    for (size_t i = 0; uid[i]; i++)
        snprintf(hex + i * 2, 3, "%02x", (unsigned char)uid[i]);
    snprintf(line, sizeof line, "AUTH EXTERNAL %s\r\n", hex);
    if (send_all(bus->fd, "", 1) < 0 || send_all(bus->fd, line, strlen(line)) < 0)
        goto failed;
    long long deadline = milliseconds() + 3000;
    size_t used = 0;
    while (used + 1 < sizeof line) {
        if (read_all(bus->fd, line + used, 1, deadline) != 1)
            goto failed;
        if (line[used++] == '\n')
            break;
    }
    line[used] = '\0';
    if (strncmp(line, "OK ", 3) || send_all(bus->fd, "BEGIN\r\n", 7) < 0 ||
        (hello && dbus_call(bus, BUS_NAME, BUS_PATH, BUS_NAME, "Hello", NULL, NULL, NULL) < 0))
        goto failed;
    return 0;

failed:
    dbus_close(bus);
    return -1;
}

int dbus_open(struct dbus_bus *bus)
{
    const char *address = getenv("DBUS_SYSTEM_BUS_ADDRESS");
    const char *path = address && strncmp(address, "unix:path=", 10) == 0 ? address + 10 :
                       "/run/dbus/system_bus_socket";
    return open_path(bus, path, 1);
}

int dbus_open_peer(struct dbus_bus *bus, const char *address)
{
    if (strncmp(address, "unix:path=", 10) != 0)
        return -1;
    return open_path(bus, address + 10, 0);
}
