/* libnac-aafs.so: Android Auto across the whole 1920x720 screen (AA_FULLSCREEN.md).
 *
 * An LD_PRELOAD library for the NAC's AndroidAutoApp
 * (ovip-sys-connsrv-androidauto.service), loaded through a systemd drop-in
 * in /run by start.d/64-aafs.sh. AndroidAutoApp asks
 * AAutoHMIUIFwkAdaptor::getVisibleArea() once, early, where its picture may
 * go, and the stock code caps the width at 1200 and centres it. Before
 * main() runs (libAAutoHMILib.so.1 is one of the app's DT_NEEDED libraries,
 * so it is mapped when this constructor runs), this library rewrites the
 * end of that method, 7 words at +0xa0, to set x = 0 and width = 1920:
 *
 *   mov r3, #0x780 ; mov r2, #0 ; str r3, [r4, #0x2c] ; str r2, [r4, #0x24] ; nop x3
 *
 * Only when every word it checks is what firmware 42.01.72.32 has there
 * (or already the patch); anything else leaves the app as it is. The
 * 1080p video setup comes from /home/root/cfg (64-aafs.sh).
 *
 * Writes one line to /tmp/nac-aafs.log: "pid=<pid> patched|already|
 * mismatch|nosymbol|mprotect ...", which 64-aafs.sh checks. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define LOG "/tmp/nac-aafs.log"
#define SYMBOL "_ZN20AAutoHMIUIFwkAdaptor14getVisibleAreaEv"
#define CHECK_AT 0x84   /* cmp r3, #0x4b0 (the 1200 cap) */
#define PATCH_AT 0xa0
#define WORDS 7

static const unsigned int cap_word = 0xe3530e4b;
static const unsigned int stock[WORDS] = {
    0x9a000005, 0xe2437e4b, 0xe3a0ce4b, 0xe1a0300c, 0xe584c02c, 0xe08220a7, 0xe5842024,
};
static const unsigned int patch[WORDS] = {
    0xe3a03d1e, /* mov r3, #0x780 */
    0xe3a02000, /* mov r2, #0 */
    0xe584302c, /* str r3, [r4, #0x2c]   width */
    0xe5842024, /* str r2, [r4, #0x24]   x */
    0xe1a00000, 0xe1a00000, 0xe1a00000,
};

static void report(const char *what, const void *at) {
    char line[96];
    int n = snprintf(line, sizeof line, "pid=%d %s %p\n", (int)getpid(), what, at);
    int fd = open(LOG, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0)
        return;
    if (n > 0)
        write(fd, line, (size_t)n < sizeof line ? (size_t)n : sizeof line - 1);
    close(fd);
}

__attribute__((constructor)) static void aafs_patch(void) {
    unsigned char *fn = dlsym(RTLD_DEFAULT, SYMBOL);
    if (!fn) {
        report("nosymbol", 0);
        return;
    }
    unsigned int *at = (unsigned int *)(fn + PATCH_AT);
    if (memcmp(at, patch, sizeof patch) == 0) {
        report("already", at);
        return;
    }
    if (*(const unsigned int *)(fn + CHECK_AT) != cap_word || memcmp(at, stock, sizeof stock) != 0) {
        report("mismatch", at);
        return;
    }
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0)
        page = 4096;
    unsigned long first = (unsigned long)at & ~(unsigned long)(page - 1);
    unsigned long len = (unsigned long)(at + WORDS) - first;
    if (mprotect((void *)first, len, PROT_READ | PROT_WRITE | PROT_EXEC) != 0) {
        report("mprotect", at);
        return;
    }
    memcpy(at, patch, sizeof patch);
    mprotect((void *)first, len, PROT_READ | PROT_EXEC);
    __builtin___clear_cache((char *)at, (char *)(at + WORDS));
    report(memcmp(at, patch, sizeof patch) == 0 ? "patched" : "mismatch", at);
}
