/* nmelib.c against memory that looks like each build of the library */
#include <stdio.h>
#include <stdlib.h>

#include "nmelib.h"

static int failures;
#define CHECK(c, ...) do { if (!(c)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); \
                           printf(__VA_ARGS__); printf("\n"); } } while (0)

static unsigned char *base;

static void put(unsigned at, unsigned word)
{
    *(unsigned *)(base + at) = word;
}

static void fill(const struct nmelib *t)
{
    put(t->version1, 0xe3a02005);
    put(t->version2, 0xe3a02005);
    put(t->dispatch, 0xe5933004);
    put(t->dispatch + 4, 0xe3081004);
    put(t->unexpected, 0xe92d4030);
    put(t->unexpected + 4, 0xe24dd014);
    put(t->route, 0xe92d4070);
    put(t->route + 4, 0xe1a04000);
    put(t->route + 8, 0xe7d00001);
    put(t->route + 0x64, 0xe12fff36);
    put(t->route + 0x68, 0xe37000fd);
    put(t->route + 0x84, 0xe12fff33);
    put(t->route + 0x88, 0xe37000fd);
    put(t->slot, (unsigned)(unsigned long)(base + t->dispatch));
}

int main(void)
{
    /* the same numbers as the table's, written out again */
    static const struct nmelib builds[] = {
        {0x61754, 0x6180c, 0x6c48c, 0x17919c, 0x6b87c, 0x6b908},
        {0x617c8, 0x61880, 0x6c500, 0x17921c, 0x6b8f0, 0x6b97c},
        {0x61b74, 0x61c2c, 0x6c8ac, 0x171a54, 0x6bc9c, 0x6bd28},
    };
    for (unsigned i = 0; i < sizeof builds / sizeof builds[0]; i++) {
        const struct nmelib *b = &builds[i], *t;
        base = calloc(1, 0x180000);
        if (!base)
            return 2;
        CHECK(!nmelib_find(base), "nothing there");
        fill(b);
        t = nmelib_find(base);
        CHECK(t && t->version1 == b->version1 && t->version2 == b->version2 && t->dispatch == b->dispatch &&
                  t->slot == b->slot && t->unexpected == b->unexpected && t->route == b->route, "build %u", i);
        put(b->slot, 0);
        CHECK(!nmelib_find(base), "build %u, another function table", i);
        fill(b);
        put(b->route + 0x88, 0);
        CHECK(!nmelib_find(base), "build %u, another router", i);
        fill(b);
        put(b->version2, 0xe3a02006);
        CHECK(!nmelib_find(base), "build %u, another version", i);
        free(base);
    }
    printf(failures ? "%d nmelib test(s) failed\n" : "nmelib tests passed\n", failures);
    return failures != 0;
}
