#define _GNU_SOURCE
#include "elm327.h"
#include "bluetooth.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static long long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int poll_until(int fd, short events, long long deadline)
{
    for (;;) {
        long long left = deadline - now_ms();
        if (left <= 0)
            return -1;
        struct pollfd tty = {.fd = fd, .events = events};
        int ready = poll(&tty, 1, (int)left);
        if (ready < 0 && errno == EINTR)
            continue;
        return ready > 0 && (tty.revents & events) ? 0 : -1;
    }
}

static int exchange(int fd, const char *command, char *reply, size_t capacity, int timeout_ms,
                    int allow_empty)
{
    char line[32];
    int length = snprintf(line, sizeof line, "%s\r", command);
    if (!capacity || length < 0 || (size_t)length >= sizeof line ||
        tcflush(fd, TCIFLUSH) < 0)
        return -1;
    /* The prompt ends a reply. The absolute deadline also bounds a noisy tty. */
    long long deadline = now_ms() + timeout_ms;
    size_t sent = 0;
    while (sent < (size_t)length) {
        if (poll_until(fd, POLLOUT, deadline) < 0)
            return -1;
        ssize_t count = write(fd, line + sent, (size_t)length - sent);
        if (count < 0 && (errno == EINTR || errno == EAGAIN))
            continue;
        if (count <= 0)
            return -1;
        sent += (size_t)count;
    }
    size_t used = 0;
    for (;;) {
        if (poll_until(fd, POLLIN, deadline) < 0)
            return -1;
        unsigned char buffer[128];
        ssize_t count = read(fd, buffer, sizeof buffer);
        if (count < 0 && (errno == EINTR || errno == EAGAIN))
            continue;
        if (count <= 0)
            return -1;
        for (ssize_t i = 0; i < count; i++) {
            unsigned char ch = buffer[i];
            if (ch == '>') {
                while (used && (reply[used - 1] == '\n' || reply[used - 1] == ' '))
                    used--;
                reply[used] = '\0';
                return used || allow_empty ? 0 : -1;
            }
            if (ch == '\r' || ch == '\n') {
                if (used == (size_t)length - 1 && memcmp(reply, command, used) == 0)
                    used = 0;
                if (used == 0 || reply[used - 1] == '\n')
                    continue;
                ch = '\n';
            }
            if (ch != '\n' && (ch < 32 || ch > 126))
                continue;
            if (used + 1 >= capacity)
                return -1;
            reply[used++] = (char)ch;
        }
    }
}

int elm327_exchange(int fd, const char *command, char *reply, size_t capacity, int timeout_ms)
{
    return exchange(fd, command, reply, capacity, timeout_ms, 0);
}

int elm327_exchange_no_reply(int fd, const char *frame, char *reply, size_t capacity, int timeout_ms)
{
    return exchange(fd, frame, reply, capacity, timeout_ms, 1);
}


int elm327_open(struct bt_session *bt, char *reply, size_t size)
{
    char tty[64];
    int fd = -1;
    if (bt_tty(bt, tty, sizeof tty) == 0 && strncmp(tty, "/dev/pts/", 9) == 0 &&
        tty[9] && tty[9 + strspn(tty + 9, "0123456789")] == '\0')
        fd = open(tty, O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
    struct termios mode;
    if (fd >= 0 && tcgetattr(fd, &mode) == 0) {
        cfmakeraw(&mode);
        if (tcsetattr(fd, TCSANOW, &mode) == 0 &&
            elm327_exchange(fd, "ATZ", reply, size, 3500) == 0 && strcasestr(reply, "ELM"))
            return fd;
    }
    if (fd >= 0)
        close(fd);
    snprintf(reply, size, "ERR ELM327 did not identify itself");
    return -1;
}
