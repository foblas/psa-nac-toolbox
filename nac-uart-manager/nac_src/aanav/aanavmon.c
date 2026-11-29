/* nac-aanavmon: prints what libnac-aanav.so sends, one JSON object per line.
 *
 *   nac-aanavmon [-t seconds]
 *
 * Binds /tmp/nac-aanav.sock (a datagram socket; the hook drops its messages
 * while nothing is bound there) and prints every datagram. -t stops after that
 * many seconds (default: run until killed). */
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

#ifndef VERSION
#define VERSION "dev"
#endif

int main(int argc, char **argv)
{
    struct sockaddr_un a;
    char buf[2048];
    int fd, opt;
    long seconds = 0;
    time_t end;

    while ((opt = getopt(argc, argv, "t:hV")) != -1) {
        switch (opt) {
        case 't':
            seconds = strtol(optarg, NULL, 10);
            break;
        case 'V':
            printf("nac-aanavmon %s\n", VERSION);
            return 0;
        default:
            fprintf(stderr, "usage: nac-aanavmon [-t seconds]\n");
            return 2;
        }
    }

    fd = socket(AF_UNIX, SOCK_DGRAM, 0);
    if (fd < 0) {
        perror("socket");
        return 1;
    }
    memset(&a, 0, sizeof a);
    a.sun_family = AF_UNIX;
    strcpy(a.sun_path, SOCK_PATH);
    unlink(SOCK_PATH);
    if (bind(fd, (struct sockaddr *)&a, sizeof a) != 0) {
        perror("bind " SOCK_PATH);
        return 1;
    }
    /* The Android Auto service runs as user conaap: let it send here */
    if (chmod(SOCK_PATH, 0666) != 0)
        perror("chmod " SOCK_PATH);
    setvbuf(stdout, NULL, _IOLBF, 0);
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
    unlink(SOCK_PATH);
    return 0;
}
