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
 * 3. The 720p crop (conn_AndroidAutoProjection.out, the Android Auto
 *    service: 65-aanav.sh adds this library to its LD_PRELOAD while the full
 *    screen is on). CGraphic::onSetVideoParams crops a 720p frame to its
 *    picture and places it at the same coordinates in the service's surface
 *    (stock: 1280x720, so 1:1). With the full screen the surface is
 *    1920x1080, and a 720p phone's 1280x480 picture sat unscaled in its top
 *    left. 8 words of the 720p branch (fixed addresses: the executable isn't
 *    position independent) become
 *
 *      mov r1, #0x500 ; mov r2, #0x258 ; mov r3, #0 ; mov r5, #0xb4
 *      mov fp, #0x780 ; mov ip, #0x384 ; add lr, sp, #0x394
 *      stm lr, {r1, r2, r3, r5, fp, ip}
 *
 *    source right/bottom 1280, 600 (left/top stay 0, 120), target 0, 180,
 *    1920, 900: the picture x1.5 on the visible middle of the surface. Fits
 *    patch 2's 720p margin (240) only. Patched here, before main(), not into
 *    the running service: a live write there crashed it (2026-12-09), likely
 *    a thread running half-old, half-new code.
 *
 * 4. Touches in the same service. The phone takes a touch in pixels of its
 *    picture (the frame minus its margins). CInputHandler::sendTouchEvent
 *    sends the finger's surface position minus half the margins, scaling it
 *    only for an 800x480 frame on a 1280x720 surface: 1:1 otherwise. Right
 *    for a 1080p phone on the 1920x1080 surface, but a 720p phone got
 *    1920x1080 surface pixels for its 1280x480 picture, so most taps fell
 *    outside it and did nothing. The scaling becomes (frame width 1280: k =
 *    2/3, as 0xaaab/65536; otherwise k = 1)
 *
 *      x = x_surface * k        y = (y_surface - 180) * k
 *
 *    (wm 0, 180 = the 1080p margin 360/2 in surface pixels, the same rows
 *    the crop shows). A 480p phone isn't scaled (not seen yet).
 *
 * In AndroidAutoApp: writes one line to /tmp/nac-aafs.log, "pid=<pid>
 * patched|already|mismatch|nosymbol|mprotect <address> fallbacks=<same
 * words>", where the first word is patch 1's (64-aafs.sh checks it). In the
 * service: "pid=<pid> crop=<same words> touch=<same words>" to
 * /tmp/nac-aafs-crop.log. Then
 * takes itself out of LD_PRELOAD, so the programs either starts don't load
 * it. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define LOG "/tmp/nac-aafs.log"
#define CROP_LOG "/tmp/nac-aafs-crop.log"
#define SERVICE_EXE "/usr/bin/conn_AndroidAutoProjection.out"
#define CROP_FN 0x762c4u /* CGraphic::onSetVideoParams (no symbol: the executable is stripped) */
#define TOUCH_FN 0x78638u /* CInputHandler::sendTouchEvent */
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

/* offsets from CROP_FN (0x762c4) */
static const struct word crop720[] = {
    {0xb4, 0xe3510002, 0xe3510002}, /* cmp r1, #2 (720p) */
    {0xbc, 0xe59f061c, 0xe59f061c}, /* ldr r0, [pc, #0x61c] (kept) */
    {0xc0, 0xe26c5c05, 0xe3a01c05}, /* rsb r5, ip, #0x500    -> mov r1, #0x500 */
    {0xc4, 0xe267ee2d, 0xe3a02f96}, /* rsb lr, r7, #0x2d0    -> mov r2, #0x258 */
    {0xc8, 0xe58dc39c, 0xe3a03000}, /* str ip, [sp, #0x39c]  -> mov r3, #0 */
    {0xcc, 0xe58d5394, 0xe3a050b4}, /* str r5, [sp, #0x394]  -> mov r5, #0xb4 */
    {0xd0, 0xe58d53a4, 0xe3a0bd1e}, /* str r5, [sp, #0x3a4]  -> mov fp, #0x780 */
    {0xd4, 0xe58d73a0, 0xe3a0cfe1}, /* str r7, [sp, #0x3a0]  -> mov ip, #0x384 */
    {0xd8, 0xe58de398, 0xe28defe5}, /* str lr, [sp, #0x398]  -> add lr, sp, #0x394 */
    {0xdc, 0xe58de3a8, 0xe88e182e}, /* str lr, [sp, #0x3a8]  -> stm lr, {r1, r2, r3, r5, fp, ip} */
    {0xe0, 0xe7960000, 0xe7960000}, /* ldr r0, [r6, r0] (kept) */
};

/* offsets from TOUCH_FN (0x78638) */
static const struct word touch_y[] = {
    {0x94, 0xe594e084, 0xe594e084}, /* ldr lr, [r4, #0x84] (frame width, kept) */
    {0x98, 0xe35e0e32, 0xe5980000}, /* cmp lr, #0x320          -> ldr r0, [r8]       x */
    {0x9c, 0x0a000078, 0xe5981004}, /* beq (800x480 scaling)    -> ldr r1, [r8, #4]   y */
    {0xa0, 0xe594c08c, 0xe35e0c05}, /* ldr ip, [r4, #0x8c]      -> cmp lr, #0x500 */
    {0xa4, 0xe5982000, 0x030acaab}, /* ldr r2, [r8]             -> movweq ip, #0xaaab (2/3) */
    {0xa8, 0xe04230ac, 0x13a0c801}, /* sub r3, r2, ip, lsr #1   -> movne ip, #0x10000 (1) */
    {0xac, 0xe589303c, 0xe24110b4}, /* str r3, [sb, #0x3c]      -> sub r1, r1, #0xb4 */
    {0xb0, 0xe5942088, 0xe0000c90}, /* ldr r2, [r4, #0x88]      -> mul r0, r0, ip */
    {0xb4, 0xe3520e1e, 0xe0010c91}, /* cmp r2, #0x1e0           -> mul r1, r1, ip */
    {0xb8, 0x0a000061, 0xe1a00840}, /* beq (480p scaling)       -> asr r0, r0, #16 */
    {0xbc, 0xe5988004, 0xe1a01841}, /* ldr r8, [r8, #4]         -> asr r1, r1, #16 */
    {0xc0, 0xe594c090, 0xe589003c}, /* ldr ip, [r4, #0x90]      -> str r0, [sb, #0x3c] */
    {0xc4, 0xe04830ac, 0xe5891040}, /* sub r3, r8, ip, lsr #1   -> str r1, [sb, #0x40] */
    {0xc8, 0xe5893040, NOP},        /* str r3, [sb, #0x40] */
    {0xcc, 0xe3570000, 0xe3570000}, /* cmp r7, #0 (kept) */
};

static const struct site sites[] = {
    {"_ZN20AAutoHMIUIFwkAdaptor14getVisibleAreaEv", visible_area,
     sizeof visible_area / sizeof *visible_area},
    {"_ZN7connsvc11androidauto2al19CAAPVideoScreenSize39getListOfAllPossibleVideoConfigurationsEv",
     fallbacks, sizeof fallbacks / sizeof *fallbacks},
};

static const struct site crop_site = {"(CGraphic::onSetVideoParams)", crop720, sizeof crop720 / sizeof *crop720};
static const struct site touch_site = {"(CInputHandler::sendTouchEvent)", touch_y, sizeof touch_y / sizeof *touch_y};

static int all(const unsigned char *fn, const struct site *s, int patched) {
    for (unsigned int i = 0; i < s->count; i++) {
        unsigned int w;
        memcpy(&w, fn + s->words[i].off, sizeof w);
        if (w != (patched ? s->words[i].patch : s->words[i].stock))
            return 0;
    }
    return 1;
}

/* Patches one site at fn (found by its symbol when fn is 0); returns what
 * happened, and its first patched address in *at. */
static const char *patch_site(const struct site *s, unsigned char *fn, void **at) {
    if (!fn)
        fn = dlsym(RTLD_DEFAULT, s->symbol);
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

static void append(const char *file, const char *line, int n) {
    int fd = open(file, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0)
        return;
    if (n > 0)
        write(fd, line, (size_t)n);
    close(fd);
}

static void report(const char *what, const void *at, const char *fallback) {
    char line[128];
    int n = snprintf(line, sizeof line, "pid=%d %s %p fallbacks=%s\n", (int)getpid(), what, at, fallback);
    if (n >= (int)sizeof line)
        n = sizeof line - 1;
    append(LOG, line, n);
}

static void report_crop(const char *what, const char *touch) {
    char line[96];
    int n = snprintf(line, sizeof line, "pid=%d crop=%s touch=%s\n", (int)getpid(), what, touch);
    if (n >= (int)sizeof line)
        n = sizeof line - 1;
    append(CROP_LOG, line, n);
}

/* The Android Auto service, not AndroidAutoApp: /proc/self/exe is SERVICE_EXE */
static int in_service(void) {
    char exe[64];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
    if (n <= 0)
        return 0;
    exe[n] = 0;
    return !strcmp(exe, SERVICE_EXE);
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
    if (in_service()) {
        const char *crop = patch_site(&crop_site, (unsigned char *)CROP_FN, &at);
        report_crop(crop, patch_site(&touch_site, (unsigned char *)TOUCH_FN, &at2));
    } else {
        const char *what = patch_site(&sites[0], 0, &at);
        const char *fallback = "skipped";
        if (!strcmp(what, "patched") || !strcmp(what, "already"))
            fallback = patch_site(&sites[1], 0, &at2);
        report(what, at, fallback);
    }
    leave_preload();
}
