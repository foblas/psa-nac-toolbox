/*
 * nac-vucspy: read a /dev/vuc_* device and print each message
 * (one read() = one message) as a hex line.
 *
 *   nac-vucspy [-t seconds] [-k] [device]   (default: 5 s, /dev/vuc_spy)
 *
 *   -t 0   no time limit: run until killed or until the output goes away
 *   -k     keep-alive: print "# <ms>" every second when nothing else is
 *          printed, so a reader that disappears (an SSH stream closed) makes
 *          the next write fail and the program exit, instead of holding the
 *          device open forever
 *
 * Output, one line per message: "<ms since start> <length>: <hex bytes>".
 * Opens the device read-only and never writes to it.
 *
 * Only read devices nobody else reads: reading /dev/vuc_<name> takes the
 * messages off that channel's queue (see VUC_SIM.md). /dev/vuc_spy is meant
 * for this: while it is open, the driver puts a copy of every frame to and
 * from the VUC there. The CAN tab of nac-uart-manager streams this program.
 */

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#ifndef VERSION
#define VERSION "dev"
#endif

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static void usage(void)
{
    fprintf(stderr, "nac-vucspy %s: usage: nac-vucspy [-t seconds (0 = no limit)] [-k] [device]\n", VERSION);
}

int main(int argc, char **argv)
{
    int seconds = 5, keepalive = 0;
    const char *dev = "/dev/vuc_spy";
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-t") == 0 && i + 1 < argc)
            seconds = atoi(argv[++i]);
        else if (strcmp(argv[i], "-k") == 0)
            keepalive = 1;
        else if (argv[i][0] == '-') {
            usage();
            return 2;
        } else
            dev = argv[i];
    }

    /* A closed pipe ends the program through a failed write (EPIPE). */
    signal(SIGPIPE, SIG_IGN);
    setvbuf(stdout, NULL, _IOLBF, 0);

    int fd = open(dev, O_RDONLY | O_NONBLOCK);
    if (fd < 0) {
        fprintf(stderr, "%s: %s\n", dev, strerror(errno));
        return 1;
    }
    long start = now_ms(), until = seconds > 0 ? start + seconds * 1000L : 0, last_out = start;
    unsigned char buf[4096];
    char line[4096 * 3 + 32];
    unsigned long count = 0;
    int rc = 0;
    for (;;) {
        long t = now_ms(), wait = 1000;
        if (until) {
            if (t >= until) break;
            if (until - t < wait) wait = until - t;
        }
        struct pollfd pf = {.fd = fd, .events = POLLIN};
        int p = poll(&pf, 1, (int)wait);
        if (p < 0 && errno != EINTR) {
            fprintf(stderr, "poll: %s\n", strerror(errno));
            rc = 1;
            break;
        }
        if (p > 0) {
            ssize_t n = read(fd, buf, sizeof buf);
            if (n < 0 && errno != EAGAIN && errno != EINTR) {
                fprintf(stderr, "read: %s\n", strerror(errno));
                rc = 1;
                break;
            }
            if (n > 0) {
                int o = snprintf(line, sizeof line, "%6ld %3d:", now_ms() - start, (int)n);
                for (ssize_t k = 0; k < n; k++) o += snprintf(line + o, sizeof line - (size_t)o, " %02x", buf[k]);
                line[o++] = '\n';
                if (fwrite(line, 1, (size_t)o, stdout) != (size_t)o || fflush(stdout)) break; /* reader gone */
                count++;
                last_out = now_ms();
            }
        }
        if (keepalive && now_ms() - last_out >= 1000) {
            if (printf("# %ld\n", now_ms() - start) < 0 || fflush(stdout)) break; /* reader gone */
            last_out = now_ms();
        }
    }
    fprintf(stderr, "%lu messages\n", count);
    close(fd);
    return rc;
}
