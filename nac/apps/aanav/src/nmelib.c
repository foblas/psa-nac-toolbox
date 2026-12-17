/* The places of the lanes patch in libNmeAndroidAuto.so: see nmelib.h */
#include "nmelib.h"

#include <stddef.h>

/* One line per build, as tools/firmware_tables.py prints it */
static const struct nmelib table[] = {
    /* version1, version2, dispatch, slot, unexpected, route */
    {0x61754, 0x6180c, 0x6c48c, 0x17919c, 0x6b87c, 0x6b908},  /* 42.01.72.32 */
    {0x617c8, 0x61880, 0x6c500, 0x17921c, 0x6b8f0, 0x6b97c},  /* 42.03.31.32, 42.03.33.42 */
    {0x61b74, 0x61c2c, 0x6c8ac, 0x171a54, 0x6bc9c, 0x6bd28},  /* 44.02, 44.06, 44.07 */
};

static int word_is(const unsigned char *base, unsigned at, unsigned want)
{
    return *(const unsigned *)(base + at) == want;
}

const struct nmelib *nmelib_find(const unsigned char *base)
{
    for (size_t i = 0; i < sizeof table / sizeof table[0]; i++) {
        const struct nmelib *t = &table[i];
        if (word_is(base, t->version1, NMELIB_VERSION_INSN) && word_is(base, t->version2, NMELIB_VERSION_INSN) &&
            word_is(base, t->dispatch, 0xe5933004U) &&      /* ldr r3, [r3, #4] */
            word_is(base, t->dispatch + 4, 0xe3081004U) &&  /* movw r1, #0x8004 */
            word_is(base, t->unexpected, 0xe92d4030U) && word_is(base, t->unexpected + 4, 0xe24dd014U) &&
            /* the router's start, its calls of both kinds and the two compares with -253 */
            word_is(base, t->route, 0xe92d4070U) && word_is(base, t->route + 4, 0xe1a04000U) &&
            word_is(base, t->route + 8, 0xe7d00001U) &&
            word_is(base, t->route + 0x64, 0xe12fff36U) && word_is(base, t->route + 0x68, 0xe37000fdU) &&
            word_is(base, t->route + 0x84, 0xe12fff33U) && word_is(base, t->route + 0x88, 0xe37000fdU) &&
            /* last: in another build this address may not be there */
            word_is(base, t->slot, (unsigned)(unsigned long)(base + t->dispatch)))
            return t;
    }
    return NULL;
}
