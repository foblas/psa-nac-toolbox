/* navmute.c against a child process that looks like NavigationApp: its name, and
 * a mapped file with the library's name and the words navmute checks. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <unistd.h>

#include "navmute.h"

static int failures;
#define CHECK(c, ...) do { if (!(c)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); \
                           printf(__VA_ARGS__); printf("\n"); } } while (0)

#define SIZE 0x18000
static unsigned words[SIZE / 4];
static const struct navmute_lib *build;  /* the one the child looks like */
static char dir[] = "/tmp/test_navmuteXXXXXX", lib[64];

static void fill(void)
{
    memset(words, 0, sizeof words);
    for (int i = 0; i < NAVMUTE_SITES; i++) {
        unsigned *fn = words + build->sites[i].start / 4;
        fn[0] = 0xe92d41f0; fn[1] = 0xe24dde82; fn[9] = 0xe58d1824;
        fn[10] = build->sites[i].call; fn[11] = 0xe2506000; fn[12] = 0x0a00001e;
    }
    unsigned *limit = words + build->speed / 4;
    limit[1] = 0xe92d43f0; limit[2] = 0xe1a04000; limit[5] = 0xe594200c;
    limit[7] = 0xe24dd00c; limit[8] = 0xe7936000; limit[0xe0 / 4] = 0xe7c87103;
    limit[NAVSPEED_AT / 4] = NAVSPEED_OWN;
}

/* The child: answers each byte on its pipe with its four call words, then the limit's */
static pid_t start(const char *name, int *ask, int *answer)
{
    int in[2], out[2];
    FILE *f = fopen(lib, "w");
    if (!f || fwrite(words, sizeof words, 1, f) != 1 || fclose(f) || pipe(in) || pipe(out))
        exit(2);
    pid_t pid = fork();
    if (!pid) {
        int fd = open(lib, O_RDONLY);
        volatile unsigned *p = mmap(NULL, SIZE, PROT_READ | PROT_EXEC, MAP_PRIVATE, fd, 0);
        char c = 0;
        prctl(PR_SET_NAME, name);
        prctl(PR_SET_PDEATHSIG, SIGKILL);
        if (p == MAP_FAILED || write(out[1], &c, 1) != 1)
            _exit(2);
        while (read(in[0], &c, 1) == 1) {
            unsigned now[NAVMUTE_SITES + 1];
            for (int i = 0; i < NAVMUTE_SITES; i++)
                now[i] = p[(build->sites[i].start + NAVMUTE_CALL) / 4];
            now[NAVMUTE_SITES] = p[(build->speed + NAVSPEED_AT) / 4];
            if (write(out[1], now, sizeof now) != sizeof now)
                break;
        }
        _exit(0);
    }
    char c;
    if (read(out[0], &c, 1) != 1)
        exit(2);
    *ask = in[1];
    *answer = out[0];
    return pid;
}

static unsigned speed;  /* the limit's word in the last answer */

static int muted(int ask, int answer)  /* 1 all, 0 none, -1 mixed or other words */
{
    unsigned now[NAVMUTE_SITES + 1];
    int nops = 0, calls = 0;
    if (write(ask, "?", 1) != 1 || read(answer, now, sizeof now) != sizeof now)
        return -2;
    speed = now[NAVMUTE_SITES];
    for (int i = 0; i < NAVMUTE_SITES; i++) {
        nops += now[i] == NAVMUTE_NOP;
        calls += now[i] == build->sites[i].call;
    }
    return nops == NAVMUTE_SITES ? 1 : calls == NAVMUTE_SITES ? 0 : -1;
}

static void stop(pid_t pid)
{
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
}

/* A second build: found by its own words, and put back with its own calls */
static void other_build_tests(void)
{
    const char *why = "";
    int ask, answer;
    for (int i = 1; i < NAVMUTE_LIBS; i++) {
        build = &navmute_libs[i];
        fill();
        pid_t pid = start(NAVMUTE_PROCESS, &ask, &answer);
        CHECK(navmute_set(1, &why) == 2 && muted(ask, answer) == 1, "build %d: muted: %s", i, why);
        CHECK(navspeed_set(50, &why) == 2 && muted(ask, answer) == 1 && speed == 0xe3a07032, "build %d: %s", i, why);
        CHECK(navmute_set(0, &why) == 2 && navspeed_set(-1, &why) == 2 && muted(ask, answer) == 0 &&
                  speed == NAVSPEED_OWN, "build %d: as it was", i);
        stop(pid);
    }
}

int main(void)
{
    const char *why = "";
    int ask, answer;
    if (!mkdtemp(dir))
        return 2;
    snprintf(lib, sizeof lib, "%s" NAVMUTE_LIBRARY ".1.0.0", dir);
    other_build_tests();
    build = &navmute_libs[0];
    fill();

    CHECK(navmute_set(1, &why) == 0 && strstr(why, "running"), "nothing to mute: %s", why);
    pid_t pid = start("SomethingElse", &ask, &answer);
    CHECK(navmute_set(1, &why) == 0 && muted(ask, answer) == 0, "another program is left alone");
    stop(pid);

    pid = start(NAVMUTE_PROCESS, &ask, &answer);
    CHECK(navmute_set(0, &why) == 1 && muted(ask, answer) == 0, "not muted: nothing to undo");
    CHECK(navmute_set(1, &why) == 2 && muted(ask, answer) == 1, "muted: %s", why);
    CHECK(navmute_set(1, &why) == 1 && muted(ask, answer) == 1, "again: already so");
    CHECK(navmute_set(0, &why) == 2 && muted(ask, answer) == 0, "unmuted");
    CHECK(navspeed_set(-1, &why) == 1 && muted(ask, answer) == 0 && speed == NAVSPEED_OWN, "its own limit");
    CHECK(navspeed_set(50, &why) == 2 && muted(ask, answer) == 0 && speed == 0xe3a07032, "our limit: %s", why);
    CHECK(navspeed_set(50, &why) == 1 && navspeed_set(255, &why) == 2 && muted(ask, answer) == 0 &&
              speed == 0xe3a070ff, "another one");
    CHECK(navspeed_set(-1, &why) == 2 && muted(ask, answer) == 0 && speed == NAVSPEED_OWN, "its own again");
    navmute_set(1, NULL);
    stop(pid);
    unsigned now[SIZE / 4];
    FILE *f = fopen(lib, "r");
    CHECK(f && fread(now, sizeof now, 1, f) == 1 && !memcmp(now, words, sizeof now), "the file is untouched");
    if (f)
        fclose(f);

    pid = start(NAVMUTE_PROCESS, &ask, &answer);
    CHECK(muted(ask, answer) == 0 && navmute_set(1, &why) == 2, "restarted: muted again");
    navspeed_set(90, NULL);
    navmute_end();
    CHECK(muted(ask, answer) == 0 && speed == NAVSPEED_OWN, "the end undoes both");
    CHECK(navspeed_set(90, &why) == 0 && muted(ask, answer) == 0 && speed == NAVSPEED_OWN, "the limit too");
    CHECK(navmute_set(1, &why) == 0 && muted(ask, answer) == 0, "and stays so");
    stop(pid);

    words[(build->speed + 0xe0) / 4]++;
    words[build->sites[3].start / 4 + 11]++;  /* the last one differs: none is touched */
    pid = start(NAVMUTE_PROCESS, &ask, &answer);
    CHECK(navmute_set(0, &why) == 0 && strstr(why, "firmware") && muted(ask, answer) == 0, "another build: %s", why);
    CHECK(navspeed_set(-1, &why) == 0 && strstr(why, "firmware"), "another build, the limit: %s", why);
    stop(pid);

    unlink(lib);
    rmdir(dir);
    printf(failures ? "%d navmute test(s) failed\n" : "navmute tests passed\n", failures);
    return failures != 0;
}
