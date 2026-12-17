/* SensorFramework's signal numbers on each firmware: see sigmap.h */
#include "sigmap.h"

#include <stdio.h>
#include <string.h>

/* One line per firmware, as tools/firmware_tables.py prints it */
static const struct sigmap table[] = {
    /* firmware      info limit high */
    {"42.01.72.32",  0,   0,    0},
    {"42.03.31.32",  0,   0,    0},
    {"42.03.33.42",  0,   0,    0},
    {"44.02.13.12",  1,   1,    14},
    {"44.02.16.52",  0,   0,    0},
    {"44.06.44.22",  0,   0,    0},
    {"44.07.05.22",  1,   1,    15},
    {"44.07.33.32",  1,   1,    15},
};

int sigmap_firmware(const char *path, char *out, size_t size)
{
    static const char mark[] = "NAC_SOC_SYS_";  /* VERSION_ID="NAC_SOC_SYS_42.01.72.32_NAC" */
    char line[256];
    size_t n = 0;
    FILE *f = fopen(path, "r");
    while (f && !n && fgets(line, sizeof line, f)) {
        const char *p = strstr(line, mark);
        if (!p)
            continue;
        p += sizeof mark - 1;
        n = strspn(p, "0123456789.");
        if (n >= size)
            n = 0;
        memcpy(out, p, n);
    }
    if (f)
        fclose(f);
    out[n] = 0;
    return n > 0;
}

const struct sigmap *sigmap_find(const char *firmware)
{
    for (size_t i = 0; i < sizeof table / sizeof table[0]; i++)
        if (!strcmp(table[i].firmware, firmware))
            return &table[i];
    return NULL;
}

struct sigmap sigmap_guess(int high)
{
    struct sigmap map = {"", high > 0, high > 0, high};
    return map;
}

int sigmap_id(const struct sigmap *map, int id)
{
    if (id >= 90 && id <= 99)
        return id + map->info;
    if (id >= 153 && id <= 159)
        return id + map->limit;
    if (id >= 900)
        return id + map->high;
    return id;
}
