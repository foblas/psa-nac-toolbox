/* The NAC's own navigation off the car's displays: see navmute.h */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "navmute.h"

/* One line per build, as tools/firmware_tables.py prints it: the send() of
 * InfoNavMsg (0x169), NavNomRueMsg (the street, 0x229), NavZoomMsg (the pop-up)
 * and NavLaneMsg (the lanes), then InfoNav2Msg::setAdvisedSpeed (0x1E9) */
const struct navmute_lib navmute_libs[NAVMUTE_LIBS] = {
    /* 42.01.72.32, 42.03.31.32, 42.03.33.42, 44.02.16.52, 44.06.44.22, 44.07.05.22, 44.07.33.32 */
    {{{0x16898, 0xebffbd24}, {0x0e6f0, 0xebffdd8e}, {0x0db8c, 0xebffe067}, {0x102b8, 0xebffd69c}}, 0x17028},
    /* 44.02.13.12 */
    {{{0x1688c, 0xebffbd27}, {0x0e6e8, 0xebffdd90}, {0x0db88, 0xebffe068}, {0x102b0, 0xebffd69e}}, 0x1701c},
};

/* around the call, the same in all four */
static const struct { unsigned offset, word; } around[] = {
    {0x00, 0xe92d41f0},  /* push {r4-r8, lr} */
    {0x04, 0xe24dde82},  /* sub sp, sp, #0x820 */
    {0x24, 0xe58d1824},  /* str r1, [sp, #0x824] */
    {0x2c, 0xe2506000},  /* subs r6, r0, #0 */
    {0x30, 0x0a00001e},  /* beq: sent */
};

/* in InfoNav2Msg::setAdvisedSpeed, around NAVSPEED_AT */
static const struct { unsigned offset, word; } speed_around[] = {
    {0x04, 0xe92d43f0},  /* push {r4-r9, lr} */
    {0x08, 0xe1a04000},  /* mov r4, r0 */
    {0x14, 0xe594200c},  /* ldr r2, [r4, #12] */
    {0x1c, 0xe24dd00c},  /* sub sp, sp, #12 */
    {0x20, 0xe7936000},  /* ldr r6, [r3, r0] */
    {0xe0, 0xe7c87103},  /* strb r7, [r8, r3, lsl #2] */
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int ended;
#define UNKNOWN "this firmware isn't in navmute.c's table"

static int is_navigation(const char *pid)
{
    char path[64], name[32] = {0};
    snprintf(path, sizeof path, "/proc/%.20s/comm", pid);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return 0;
    ssize_t n = read(fd, name, sizeof name - 1);
    close(fd);
    return n > 0 && !strcmp(name, NAVMUTE_PROCESS "\n");
}

/* Where the library's code starts in the process, 0 when it isn't there */
static uint64_t library_base(const char *pid)
{
    char path[64], line[512];
    uint64_t base = 0;
    snprintf(path, sizeof path, "/proc/%.20s/maps", pid);
    FILE *f = fopen(path, "re");
    while (f && !base && fgets(line, sizeof line, f)) {
        unsigned long long from, to, offset;
        char perms[8];
        if (strstr(line, NAVMUTE_LIBRARY) &&
            sscanf(line, "%llx-%llx %7s %llx", &from, &to, perms, &offset) == 4 && perms[2] == 'x' && offset == 0)
            base = from;
    }
    if (f)
        fclose(f);
    return base;
}

static int get_word(int mem, uint64_t at, unsigned *word)
{
    return pread64(mem, word, sizeof *word, (off64_t)at) == (ssize_t)sizeof *word;
}

/* Its memory, with the library's base in *base; -1 with *why */
static int open_memory(const char *pid, uint64_t *base, const char **why)
{
    char path[64];
    *base = library_base(pid);
    if (!*base) {
        *why = "its display library isn't loaded";
        return -1;
    }
    snprintf(path, sizeof path, "/proc/%.20s/mem", pid);
    int mem = open(path, O_RDWR | O_CLOEXEC);
    if (mem < 0)
        *why = "no access to its memory";
    return mem;
}

/* Every word checked is as this build has it, or as we left it: the calls now
 * in calls, the limit's instruction in *speed */
static int speed_is(int mem, uint64_t base, const struct navmute_lib *lib, unsigned *speed)
{
    unsigned word;
    for (size_t k = 0; k < sizeof speed_around / sizeof *speed_around; k++)
        if (!get_word(mem, base + lib->speed + speed_around[k].offset, &word) || word != speed_around[k].word)
            return 0;
    return get_word(mem, base + lib->speed + NAVSPEED_AT, speed) &&
           (*speed == NAVSPEED_OWN || (*speed & ~255u) == NAVSPEED_OURS);
}

static int calls_are(int mem, uint64_t base, const struct navmute_lib *lib, unsigned *calls)
{
    unsigned word;
    for (int i = 0; i < NAVMUTE_SITES; i++) {
        uint64_t start = base + lib->sites[i].start;
        for (size_t k = 0; k < sizeof around / sizeof *around; k++)
            if (!get_word(mem, start + around[k].offset, &word) || word != around[k].word)
                return 0;
        if (!get_word(mem, start + NAVMUTE_CALL, &calls[i]) ||
            (calls[i] != lib->sites[i].call && calls[i] != NAVMUTE_NOP))
            return 0;
    }
    return 1;
}

static int set_speed(const char *pid, int value, const char **why)
{
    uint64_t base;
    int mem = open_memory(pid, &base, why);
    if (mem < 0)
        return 0;
    unsigned now, want = value < 0 ? NAVSPEED_OWN : NAVSPEED_OURS | (unsigned)(value & 255);
    const struct navmute_lib *lib = navmute_libs, *end = navmute_libs + NAVMUTE_LIBS;
    while (lib < end && !speed_is(mem, base, lib, &now))
        lib++;
    int result = 1;
    if (lib == end) {
        *why = UNKNOWN;
        result = 0;
    } else if (now != want) {
        result = 2;
        if (pwrite64(mem, &want, sizeof want, (off64_t)(base + lib->speed + NAVSPEED_AT)) != (ssize_t)sizeof want) {
            *why = "writing its memory failed";
            result = 0;
        }
    }
    close(mem);
    return result;
}

static int set_process(const char *pid, int on, const char **why)
{
    uint64_t base;
    int mem = open_memory(pid, &base, why);
    if (mem < 0)
        return 0;
    /* everything checked before anything is written */
    unsigned now[NAVMUTE_SITES];
    const struct navmute_lib *lib = navmute_libs, *end = navmute_libs + NAVMUTE_LIBS;
    while (lib < end && !calls_are(mem, base, lib, now))
        lib++;
    int result = lib < end;
    if (!result)
        *why = UNKNOWN;
    for (int i = 0; i < NAVMUTE_SITES && result; i++) {
        unsigned want = on ? NAVMUTE_NOP : lib->sites[i].call;
        uint64_t at = base + lib->sites[i].start + NAVMUTE_CALL;
        if (now[i] == want)
            continue;
        if (pwrite64(mem, &want, sizeof want, (off64_t)at) != (ssize_t)sizeof want) {
            *why = "writing its memory failed";
            result = 0;
        } else {
            result = 2;
        }
    }
    close(mem);
    return result;
}

/* set (set_process or set_speed) on the running NavigationApp */
static int set_locked(int (*set)(const char *, int, const char **), int value, const char **why)
{
    DIR *proc = opendir("/proc");
    struct dirent *entry;
    int result = 0;
    *why = "it isn't running";
    while (proc && !result && (entry = readdir(proc)))
        if (isdigit((unsigned char)entry->d_name[0]) && is_navigation(entry->d_name))
            result = set(entry->d_name, value, why);
    if (proc)
        closedir(proc);
    return result;
}

int navmute_set(int on, const char **why)
{
    const char *ignored;
    int result = 0;
    if (!why)
        why = &ignored;
    pthread_mutex_lock(&lock);
    if (on && ended)
        *why = "the service is ending";
    else
        result = set_locked(set_process, on, why);
    pthread_mutex_unlock(&lock);
    return result;
}

int navspeed_set(int value, const char **why)
{
    const char *ignored;
    int result = 0;
    if (!why)
        why = &ignored;
    pthread_mutex_lock(&lock);
    if (value >= 0 && ended)
        *why = "the service is ending";
    else
        result = set_locked(set_speed, value, why);
    pthread_mutex_unlock(&lock);
    return result;
}

void navmute_end(void)
{
    const char *why;
    pthread_mutex_lock(&lock);
    ended = 1;
    set_locked(set_process, 0, &why);
    set_locked(set_speed, -1, &why);
    pthread_mutex_unlock(&lock);
}
