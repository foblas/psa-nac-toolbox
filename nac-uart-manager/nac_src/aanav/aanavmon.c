/* nac-aanavmon: prints what libnac-aanav.so sends, one JSON object per line.
 *
 *   nac-aanavmon [-t seconds] [-S socket]
 *
 * The hook sends each message as one datagram to /tmp/nac-aanav.sock (-S) and
 * drops it while nothing is bound there. When nothing holds that socket,
 * nac-aanavmon binds it itself. When nac-appserver does (it is the socket's one
 * reader while it runs), nac-aanavmon binds <socket>.mon instead, where the
 * service passes on a copy of every message, and says so on a first
 * "# copies from nac-appserver" line. -t stops after that many seconds
 * (default: run until killed). */
#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define SOCK_PATH "/tmp/nac-aanav.sock"
#define MON_SUFFIX ".mon" /* NAV_MON_SUFFIX in appserver/nav.h */

#ifndef VERSION
#define VERSION "dev"
#endif

static void set_path(struct sockaddr_un *a, const char *path, const char *suffix)
{
    memset(a, 0, sizeof *a);
    a->sun_family = AF_UNIX;
    snprintf(a->sun_path, sizeof a->sun_path, "%s%s", path, suffix);
}

/* Someone has the socket bound (a connect succeeds); a leftover file doesn't count */
static int held(const char *path)
{
    struct sockaddr_un a;
    int fd = socket(AF_UNIX, SOCK_DGRAM, 0), r;

    if (fd < 0)
        return 0;
    set_path(&a, path, "");
    r = connect(fd, (struct sockaddr *)&a, sizeof a) == 0;
    close(fd);
    return r;
}

int main(int argc, char **argv)
{
    struct sockaddr_un a;
    char buf[2048];
    const char *path = SOCK_PATH;
    int fd, opt, copies;
    long seconds = 0;
    time_t end;

    while ((opt = getopt(argc, argv, "t:S:hV")) != -1) {
        switch (opt) {
        case 't':
            seconds = strtol(optarg, NULL, 10);
            break;
        case 'S':
            path = optarg;
            break;
        case 'V':
            printf("nac-aanavmon %s\n", VERSION);
            return 0;
        default:
            fprintf(stderr, "usage: nac-aanavmon [-t seconds] [-S socket]\n");
            return 2;
        }
    }
    if (strlen(path) + strlen(MON_SUFFIX) >= sizeof a.sun_path) {
        fprintf(stderr, "socket path too long: %s\n", path);
        return 2;
    }

    fd = socket(AF_UNIX, SOCK_DGRAM, 0);
    if (fd < 0) {
        perror("socket");
        return 1;
    }
    copies = held(path);
    set_path(&a, path, copies ? MON_SUFFIX : "");
    unlink(a.sun_path);
    if (bind(fd, (struct sockaddr *)&a, sizeof a) != 0) {
        fprintf(stderr, "bind %s: %s\n", a.sun_path, strerror(errno));
        return 1;
    }
    /* The Android Auto service runs as user conaap: let it send here */
    if (!copies && chmod(a.sun_path, 0666) != 0)
        perror("chmod");
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (copies)
        printf("# copies from nac-appserver\n");
    end = time(NULL) + seconds;

    for (;;) {
        struct pollfd p = {fd, POLLIN, 0};
        int wait = -1, n;

        if (seconds > 0) {
            long left = (long)(end - time(NULL));
            if (left <= 0)
                break;
            wait = (int)(left * 1000);
        }
        n = poll(&p, 1, wait);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            break;
        n = recv(fd, buf, sizeof buf - 1, 0);
        if (n > 0) {
            buf[n] = 0;
            printf("%s\n", buf);
        }
    }
    unlink(a.sun_path);
    return 0;
}
