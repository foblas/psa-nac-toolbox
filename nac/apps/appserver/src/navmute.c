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

const struct navmute_site navmute_sites[NAVMUTE_SITES] = {
    {0x16898, 0xebffbd24},  /* InfoNavMsg::send: 0x169 */
    {0x0e6f0, 0xebffdd8e},  /* NavNomRueMsg::send: the street, 0x229 */
    {0x0db8c, 0xebffe067},  /* NavZoomMsg::send: the pop-up */
    {0x102b8, 0xebffd69c},  /* NavLaneMsg::send: the lanes */
};

/* around the call, the same in all four */
static const struct { unsigned offset, word; } around[] = {
    {0x00, 0xe92d41f0},  /* push {r4-r8, lr} */
    {0x04, 0xe24dde82},  /* sub sp, sp, #0x820 */
    {0x24, 0xe58d1824},  /* str r1, [sp, #0x824] */
    {0x2c, 0xe2506000},  /* subs r6, r0, #0 */
    {0x30, 0x0a00001e},  /* beq: sent */
};

/* around NAVSPEED_AT in InfoNav2Msg::setAdvisedSpeed */
static const struct { unsigned at, word; } speed_around[] = {
    {0x1702c, 0xe92d43f0},  /* push {r4-r9, lr} */
    {0x17030, 0xe1a04000},  /* mov r4, r0 */
    {0x1703c, 0xe594200c},  /* ldr r2, [r4, #12] */
    {0x17044, 0xe24dd00c},  /* sub sp, sp, #12 */
    {0x17048, 0xe7936000},  /* ldr r6, [r3, r0] */
    {0x17108, 0xe7c87103},  /* strb r7, [r8, r3, lsl #2] */
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static int ended;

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

static int set_speed(const char *pid, int value, const char **why)
{
    uint64_t base;
    int mem = open_memory(pid, &base, why);
    if (mem < 0)
        return 0;
    unsigned now, word, want = value < 0 ? NAVSPEED_OWN : NAVSPEED_OURS | (unsigned)(value & 255);
    int result = 1;
    for (size_t k = 0; k < sizeof speed_around / sizeof *speed_around; k++)
        if (!get_word(mem, base + speed_around[k].at, &word) || word != speed_around[k].word)
            result = 0;
    if (!get_word(mem, base + NAVSPEED_AT, &now) || (now != NAVSPEED_OWN && (now & ~255u) != NAVSPEED_OURS))
        result = 0;
    if (!result) {
        *why = "not the firmware this was made for";
    } else if (now != want) {
        result = 2;
        if (pwrite64(mem, &want, sizeof want, (off64_t)(base + NAVSPEED_AT)) != (ssize_t)sizeof want) {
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
    unsigned now[NAVMUTE_SITES], word;
    int result = 1;
    for (int i = 0; i < NAVMUTE_SITES && result; i++) {
        uint64_t start = base + navmute_sites[i].start;
        for (size_t k = 0; k < sizeof around / sizeof *around; k++)
            if (!get_word(mem, start + around[k].offset, &word) || word != around[k].word)
                result = 0;
        if (!get_word(mem, start + NAVMUTE_CALL, &now[i]) ||
            (now[i] != navmute_sites[i].call && now[i] != NAVMUTE_NOP))
            result = 0;
    }
    if (!result)
        *why = "not the firmware this was made for";
    for (int i = 0; i < NAVMUTE_SITES && result; i++) {
        unsigned want = on ? NAVMUTE_NOP : navmute_sites[i].call;
        uint64_t at = base + navmute_sites[i].start + NAVMUTE_CALL;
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
