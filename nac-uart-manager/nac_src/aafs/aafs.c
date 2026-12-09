/* libnac-aafs.so: Android Auto across the whole 1920x720 screen (AA_FULLSCREEN.md).
 *
 * An LD_PRELOAD library for the NAC's AndroidAutoApp
 * (ovip-sys-connsrv-androidauto.service), loaded through a systemd drop-in
 * in /run by start.d/64-aafs.sh. Both libraries it patches are among the
 * app's DT_NEEDED libraries, so they are mapped when this constructor runs,
 * before main(). Two patches, each only when every word it checks is what
 * firmware 42.01.72.32 has there (or already the patch):
 *
 * 1. Where the picture goes (libAAutoHMILib.so.1). AndroidAutoApp asks
 *    AAutoHMIUIFwkAdaptor::getVisibleArea() once, early, and the stock code
 *    caps the width at 1200 and centres it. 7 words at +0xa0 become
 *
 *      mov r3, #0x780 ; mov r2, #0 ; str r3, [r4, #0x2c] ; str r2, [r4, #0x24] ; nop x3
 *
 *    (x = 0, width = 1920). Without it there is no full screen: anything
 *    else leaves the app as it is.
 *
 * 2. The fallback video configurations (libAndroidAutoAppLogic.so).
 *    CAAPVideoScreenSize::getListOfAllPossibleVideoConfigurations() offers
 *    the phone the configured one (1080p, from /home/root/cfg, height margin
 *    360) plus 720p and 480p, but copies the 1080p margins into them. A phone
 *    that takes 720p (wireless phones do) then draws 1280x360 of picture,
 *    shown letterboxed and too big. Three words of the 1080p branch become
 *
 *      +0xec  str r3, [sp, #0xc]   720p: height margin 240 (r3 = 0xf0 there)
 *      +0xfc  nop                  (was: additional depth = 0, as inherited)
 *      +0x118 str r2, [sp, #0xc]   480p: height margin 160 (r2 = 0xa0 there)
 *
 *    so each frame keeps 1920x720 worth of picture once scaled to the
 *    1920x1080 surface. Fits 64-aafs.sh's cfg (margin 360) only.
 *
 * Writes one line to /tmp/nac-aafs.log: "pid=<pid> patched|already|
 * mismatch|nosymbol|mprotect <address> fallbacks=<same words>", where the
 * first word is patch 1's (64-aafs.sh checks it). Then takes itself out of
 * LD_PRELOAD, so the programs AndroidAutoApp starts don't load it. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define LOG "/tmp/nac-aafs.log"
#define NOP 0xe1a00000u

struct word {
    unsigned int off, stock, patch; /* stock == patch: only checked */
};

struct site {
    const char *symbol;
    const struct word *words;
    unsigned int count;
};

static const struct word visible_area[] = {
    {0x84, 0xe3530e4b, 0xe3530e4b}, /* cmp r3, #0x4b0 (the 1200 cap) */
    {0xa0, 0x9a000005, 0xe3a03d1e}, /* mov r3, #0x780 */
    {0xa4, 0xe2437e4b, 0xe3a02000}, /* mov r2, #0 */
    {0xa8, 0xe3a0ce4b, 0xe584302c}, /* str r3, [r4, #0x2c]   width */
    {0xac, 0xe1a0300c, 0xe5842024}, /* str r2, [r4, #0x24]   x */
    {0xb0, 0xe584c02c, NOP},
    {0xb4, 0xe08220a7, NOP},
    {0xb8, 0xe5842024, NOP},
};

static const struct word fallbacks[] = {
    {0xa8, 0xe35c0003, 0xe35c0003},  /* cmp ip, #3 (the 1080p branch) */
    {0xe8, 0xe3a030f0, 0xe3a030f0},  /* mov r3, #0xf0 */
    {0xec, 0xe3a04000, 0xe58d300c},  /* mov r4, #0 -> str r3, [sp, #0xc] */
    {0xfc, 0xe58d4020, NOP},         /* str r4, [sp, #0x20] -> nop */
    {0x10c, 0xe3a020a0, 0xe3a020a0}, /* mov r2, #0xa0 */
    {0x118, 0xe58d4020, 0xe58d200c}, /* str r4, [sp, #0x20] -> str r2, [sp, #0xc] */
};

static const struct site sites[] = {
    {"_ZN20AAutoHMIUIFwkAdaptor14getVisibleAreaEv", visible_area,
     sizeof visible_area / sizeof *visible_area},
    {"_ZN7connsvc11androidauto2al19CAAPVideoScreenSize39getListOfAllPossibleVideoConfigurationsEv",
     fallbacks, sizeof fallbacks / sizeof *fallbacks},
};

static int all(const unsigned char *fn, const struct site *s, int patched) {
    for (unsigned int i = 0; i < s->count; i++) {
        unsigned int w;
        memcpy(&w, fn + s->words[i].off, sizeof w);
        if (w != (patched ? s->words[i].patch : s->words[i].stock))
            return 0;
    }
    return 1;
}

/* Patches one site; returns what happened, and its first patched address in *at. */
static const char *patch_site(const struct site *s, void **at) {
    unsigned char *fn = dlsym(RTLD_DEFAULT, s->symbol);
    *at = 0;
    if (!fn)
        return "nosymbol";
    unsigned int lo = s->words[0].off, hi = lo;
    for (unsigned int i = 0; i < s->count; i++) {
        if (s->words[i].off < lo)
            lo = s->words[i].off;
        if (s->words[i].off > hi)
            hi = s->words[i].off;
        if (!*at && s->words[i].stock != s->words[i].patch)
            *at = fn + s->words[i].off;
    }
    if (all(fn, s, 1))
        return "already";
    if (!all(fn, s, 0))
        return "mismatch";
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0)
        page = 4096;
    unsigned long first = (unsigned long)(fn + lo) & ~(unsigned long)(page - 1);
    unsigned long len = (unsigned long)(fn + hi + 4) - first;
    if (mprotect((void *)first, len, PROT_READ | PROT_WRITE | PROT_EXEC) != 0)
        return "mprotect";
    for (unsigned int i = 0; i < s->count; i++)
        memcpy(fn + s->words[i].off, &s->words[i].patch, sizeof(unsigned int));
    mprotect((void *)first, len, PROT_READ | PROT_EXEC);
    __builtin___clear_cache((char *)(fn + lo), (char *)(fn + hi + 4));
    return all(fn, s, 1) ? "patched" : "mismatch";
}

static void report(const char *what, const void *at, const char *fallback) {
    char line[128];
    int n = snprintf(line, sizeof line, "pid=%d %s %p fallbacks=%s\n", (int)getpid(), what, at, fallback);
    int fd = open(LOG, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0)
        return;
    if (n > 0)
        write(fd, line, (size_t)n < sizeof line ? (size_t)n : sizeof line - 1);
    close(fd);
}

/* Takes this library out of LD_PRELOAD (space- or colon-separated), keeping any other entries. */
static void leave_preload(void) {
    static const char base[] = "libnac-aafs.so";
    const char *env = getenv("LD_PRELOAD");
    if (!env)
        return;
    char kept[512];
    size_t k = 0;
    const char *p = env;
    size_t blen = strlen(base);
    while (*p) {
        size_t n = strcspn(p, " :");
        const char *name = p + n; /* the entry's file name, after its last '/' */
        while (name > p && name[-1] != '/')
            name--;
        int ours = (size_t)(p + n - name) == blen && !memcmp(name, base, blen);
        if (n && !ours && k + n + 2 < sizeof kept) {
            if (k)
                kept[k++] = ' ';
            memcpy(kept + k, p, n);
            k += n;
        }
        p += n;
        while (*p == ' ' || *p == ':')
            p++;
    }
    kept[k] = 0;
    if (k)
        setenv("LD_PRELOAD", kept, 1);
    else
        unsetenv("LD_PRELOAD");
}

__attribute__((constructor)) static void aafs_patch(void) {
    void *at, *at2;
    const char *what = patch_site(&sites[0], &at);
    const char *fallback = "skipped";
    if (!strcmp(what, "patched") || !strcmp(what, "already"))
        fallback = patch_site(&sites[1], &at2);
    report(what, at, fallback);
    leave_preload();
}
