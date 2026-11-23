#define _GNU_SOURCE
#include "spy.h"

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "carstate.h"
#include "frames.h"

#define MAX_CLIENTS 8
#define MAX_COPY 4096

static const char *spy_device;
static int clients[MAX_CLIENTS];
static int nclients;
static pthread_mutex_t clients_lock = PTHREAD_MUTEX_INITIALIZER;
static unsigned long copies;

static uint32_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)(ts.tv_sec * 1000u + ts.tv_nsec / 1000000u);
}

/* Like canmon.py's can_frame(): a channel-2 message from the VUC is
 *   03|04 <VUC ms, 4> <ID, 2 BE> <len> <data>   or   01 <ID, 2 BE> <len> <data>,
 * the other types (06..0e, 80+) are status messages. */
int spy_can_frame(const uint8_t *copy, size_t len, uint32_t *id, const uint8_t **data, int *dlc)
{
    if (len < 13 || copy[0] != 1 || copy[8] != 0xAA || copy[9] != 0xAA)
        return 0;
    size_t plen = copy[11];
    if (plen > len - 12)
        plen = len - 12;
    const uint8_t *payload = copy + 12;
    if (plen < 2 || payload[0] != 0x02)
        return 0;
    const uint8_t *p = payload + 1;
    size_t n = plen - 1;
    int kind = p[0];
    size_t head;
    if (kind == 0x03 || kind == 0x04) {
        if (n < 8)
            return 0;
        *id = (uint32_t)p[5] << 8 | p[6];
        head = 7;
    } else if (kind == 0x06 || kind == 0x07 || kind == 0x08 || kind == 0x09 || kind == 0x0A || kind == 0x0B ||
               kind == 0x0C || kind == 0x0E || kind >= 0x80 || n < 4) {
        return 0;
    } else {
        *id = (uint32_t)p[1] << 8 | p[2];
        head = 3;
    }
    size_t count = p[head];
    if (count > n - head - 1)
        count = n - head - 1;
    if (count > 8)
        count = 8;
    *data = p + head + 1;
    *dlc = (int)count;
    return 1;
}

static void pass_on(const uint8_t *copy, size_t len)
{
    pthread_mutex_lock(&clients_lock);
    for (int i = 0; i < nclients;) {
        ssize_t r = send(clients[i], copy, len, MSG_DONTWAIT | MSG_NOSIGNAL);
        if (r < 0 && errno != EAGAIN && errno != EWOULDBLOCK) {  /* gone; a slow one just misses this copy */
            close(clients[i]);
            clients[i] = clients[--nclients];
            continue;
        }
        i++;
    }
    pthread_mutex_unlock(&clients_lock);
}

static void handle_copy(const uint8_t *copy, size_t len)
{
    __sync_fetch_and_add(&copies, 1);
    uint32_t id;
    const uint8_t *data;
    int dlc;
    if (spy_can_frame(copy, len, &id, &data, &dlc)) {
        uint32_t now = now_ms();
        carstate_feed(id, data, dlc, now);
        frames_feed(id, data, dlc, now);
    }
    pass_on(copy, len);
}

static int read_exact(int fd, void *out, size_t len)
{
    char *p = out;
    while (len > 0) {
        ssize_t n = read(fd, p, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

static void *reader_thread(void *arg)
{
    (void)arg;
    uint8_t buf[MAX_COPY];
    int complained = 0;
    for (;;) {
        int fd = open(spy_device, O_RDONLY);
        if (fd < 0) {
            if (!complained++)
                fprintf(stderr, "spy: can't open %s: %s (retrying)\n", spy_device, strerror(errno));
            sleep(3);
            continue;
        }
        complained = 0;
        struct stat st;
        int device = fstat(fd, &st) == 0 && S_ISCHR(st.st_mode);
        for (;;) {
            ssize_t n;
            if (device) {
                n = read(fd, buf, sizeof buf);  /* one read = one copy */
                if (n < 0 && errno == EINTR)
                    continue;
            } else {
                uint8_t head[2];
                if (read_exact(fd, head, 2) < 0)
                    break;
                n = head[0] | head[1] << 8;
                if (n > (ssize_t)sizeof buf || read_exact(fd, buf, (size_t)n) < 0)
                    break;
            }
            if (n <= 0)
                break;
            handle_copy(buf, (size_t)n);
        }
        close(fd);
        if (device)
            sleep(1);
        else
            usleep(100000);  /* a test FIFO: reopen for the next writer */
    }
    return NULL;
}

static void *accept_thread(void *arg)
{
    int srv = (int)(intptr_t)arg;
    for (;;) {
        int fd = accept(srv, NULL, NULL);
        if (fd < 0) {
            if (errno == EINTR)
                continue;
            sleep(1);
            continue;
        }
        pthread_mutex_lock(&clients_lock);
        if (nclients < MAX_CLIENTS)
            clients[nclients++] = fd;
        else
            close(fd);
        pthread_mutex_unlock(&clients_lock);
    }
    return NULL;
}

void spy_start(const char *device, const char *socket_path)
{
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&attr, 64 * 1024);
    pthread_t t;
    if (socket_path && *socket_path) {
        int srv = socket(AF_UNIX, SOCK_SEQPACKET, 0);
        struct sockaddr_un sun;
        memset(&sun, 0, sizeof sun);
        sun.sun_family = AF_UNIX;
        snprintf(sun.sun_path, sizeof sun.sun_path, "%s", socket_path);
        unlink(socket_path);
        if (srv < 0 || bind(srv, (struct sockaddr *)&sun, sizeof sun) < 0 || listen(srv, 4) < 0) {
            fprintf(stderr, "spy: can't serve %s: %s\n", socket_path, strerror(errno));
            if (srv >= 0)
                close(srv);
        } else {
            pthread_create(&t, &attr, accept_thread, (void *)(intptr_t)srv);
        }
    }
    spy_device = device;
    pthread_create(&t, &attr, reader_thread, NULL);
}

unsigned long spy_copies(void)
{
    return __sync_fetch_and_add(&copies, 0);
}
