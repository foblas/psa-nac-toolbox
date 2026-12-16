/* Reader and road matcher for the speed limit maps: see speedmap.h */
#define _GNU_SOURCE
#include "speedmap.h"

#include <fcntl.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define HEADER 96
#define UNIT 1e-5               /* degrees */
#define CELL 1000               /* units */
#define METRES (111320 * UNIT)  /* per unit, north */
#define MAX_CELL (4 * 1024 * 1024)
#define SERVICE 8               /* the class of car park lanes and yards */
#define CLASSES 15
#define ONEWAY 1

static uint32_t u32(const unsigned char *p)
{
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static int s16(const unsigned char *p)
{
    return (int16_t)(p[0] | p[1] << 8);
}

static int read_at(int fd, void *to, size_t size, uint64_t at)
{
    size_t done = 0;
    while (done < size) {
        ssize_t n = pread64(fd, (char *)to + done, size - done, (off64_t)(at + done));
        if (n <= 0)
            return -1;
        done += (size_t)n;
    }
    return 0;
}

int speedmap_open(struct speedmap *m, const char *path, const char **why)
{
    unsigned char h[HEADER];
    struct stat64 st;
    memset(m, 0, sizeof *m);
    m->cell_index = -1;
    *why = "can't be read";
    m->fd = open(path, O_RDONLY | O_CLOEXEC);
    if (m->fd < 0)
        return -1;
    if (fstat64(m->fd, &st) != 0 || !S_ISREG(st.st_mode))
        goto bad;
    *why = "not a speed limit map";
    if (st.st_size < HEADER || read_at(m->fd, h, sizeof h, 0) < 0 || memcmp(h, "NACSPEED", 8))
        goto bad;
    *why = "made for another version of the app";
    if ((h[8] | h[9] << 8) != 1)
        goto bad;
    memcpy(m->region, h + 12, 32);
    *why = "damaged (header)";
    size_t len = strnlen(m->region, sizeof m->region);
    if (!len || len == sizeof m->region ||
        strspn(m->region, "abcdefghijklmnopqrstuvwxyz0123456789-") != len || m->region[0] == '-')
        goto bad;
    m->date = u32(h + 44);
    m->west = (int32_t)u32(h + 48);
    m->south = (int32_t)u32(h + 52);
    m->ncols = u32(h + 56);
    m->nrows = u32(h + 60);
    m->nroads = u32(h + 64);
    m->runs_size = u32(h + 68);
    m->names_size = u32(h + 72);
    m->crc = u32(h + 76);
    if (m->date < 20000101 || m->date > 99991231 || !m->ncols || !m->nrows || m->ncols > 36000 || m->nrows > 18000)
        goto bad;
    m->cells = HEADER;
    m->runs = m->cells + 4 * ((uint64_t)m->ncols * m->nrows + 1);
    m->roads = m->runs + m->runs_size;
    m->names = m->roads + 8 * (uint64_t)m->nroads;
    *why = "damaged (size)";
    if ((uint64_t)st.st_size != m->names + m->names_size)
        goto bad;
    *why = "";
    return 0;
bad:
    close(m->fd);
    m->fd = -1;
    return -1;
}

void speedmap_close(struct speedmap *m)
{
    if (m->fd >= 0)
        close(m->fd);
    free(m->cell);
    m->fd = -1;
    m->cell = NULL;
    m->cell_index = -1;
}

int speedmap_verify(struct speedmap *m, const char **why)
{
    uint32_t table[256], crc = 0xffffffffu;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = c & 1 ? 0xedb88320u ^ c >> 1 : c >> 1;
        table[i] = c;
    }
    size_t size = 256 * 1024;
    unsigned char *buf = malloc(size);
    uint64_t at = HEADER, end = m->names + m->names_size;
    *why = buf ? "can't be read" : "no memory";
    while (buf && at < end) {
        size_t n = end - at < size ? (size_t)(end - at) : size;
        if (read_at(m->fd, buf, n, at) < 0)
            break;
        for (size_t i = 0; i < n; i++)
            crc = table[(crc ^ buf[i]) & 255] ^ crc >> 8;
        at += n;
    }
    free(buf);
    if (at < end)
        return -1;
    *why = "damaged (checksum)";
    return ~crc == m->crc ? 0 : -1;
}

/* The cell's runs into m->cell: 0, or -1 */
static int read_cell(struct speedmap *m, int64_t index)
{
    unsigned char b[8];
    if (index == m->cell_index)
        return 0;
    m->cell_index = -1;
    if (read_at(m->fd, b, sizeof b, m->cells + 4 * (uint64_t)index) < 0)
        return -1;
    uint32_t from = u32(b), to = u32(b + 4);
    if (from > to || to > m->runs_size || to - from > MAX_CELL)
        return -1;
    free(m->cell);
    m->cell_size = to - from;
    m->cell = malloc(m->cell_size + 1);
    if (!m->cell || read_at(m->fd, m->cell, m->cell_size, m->runs + from) < 0)
        return -1;
    m->cell_index = index;
    return 0;
}

static int read_name(struct speedmap *m, uint32_t at, char *out, size_t size)
{
    if (at >= m->names_size)
        return -1;
    size_t n = m->names_size - at < size - 1 ? m->names_size - at : size - 1;
    if (read_at(m->fd, out, n, m->names + at) < 0)
        return -1;
    out[n] = '\0';
    return 0;
}

double speedmap_distance(double lat1, double lon1, double lat2, double lon2)
{
    double y = (lat2 - lat1) * 111320, x = (lon2 - lon1) * 111320 * cos(lat1 * M_PI / 180);
    return hypot(x, y);
}

int speedmap_find(struct speedmap *m, double lat, double lon, double heading, const char *previous,
                  struct speedmap_match *match)
{
    double x = lon / UNIT - m->west, y = lat / UNIT - m->south;
    if (m->fd < 0)
        return -1;
    if (!(x >= 0 && y >= 0 && x < (double)m->ncols * CELL && y < (double)m->nrows * CELL))
        return 0;
    int64_t col = (int64_t)(x / CELL), row = (int64_t)(y / CELL);
    if (read_cell(m, row * m->ncols + col) < 0)
        return -1;
    x -= (double)(col * CELL);
    y -= (double)(row * CELL);
    double ky = METRES, kx = METRES * cos(lat * M_PI / 180);
    int found = 0;
    const unsigned char *p = m->cell, *end = p + m->cell_size;
    while (end - p >= 6) {
        uint32_t road = u32(p);
        int n = p[4], have = 0, fwd = 0, back = 0, cls = 0, flags = 0;
        char name[sizeof match->name] = "";
        const unsigned char *pts = p + 6;
        if (road >= m->nroads || end - pts < 4 * n)
            return -1;
        p = pts + 4 * n;
        for (int i = 0; i + 1 < n; i++, pts += 4) {
            double x1 = (s16(pts) - x) * kx, y1 = (s16(pts + 2) - y) * ky;
            double dx = (s16(pts + 4) - x) * kx - x1, dy = (s16(pts + 6) - y) * ky - y1;
            double length2 = dx * dx + dy * dy;
            if (length2 == 0)
                continue;
            double t = fmin(1, fmax(0, -(x1 * dx + y1 * dy) / length2));
            double dist = hypot(x1 + t * dx, y1 + t * dy), cost = dist;
            if (dist > SPEEDMAP_REACH)
                continue;
            if (!have) {
                unsigned char r[8];
                if (read_at(m->fd, r, sizeof r, m->roads + 8 * (uint64_t)road) < 0 || r[6] >= CLASSES ||
                    read_name(m, u32(r), name, sizeof name) < 0)
                    return -1;
                fwd = r[4];
                back = r[5];
                cls = r[6];
                flags = r[7];
                have = 1;
            }
            int against = 0;
            if (heading >= 0) {
                double off = fabs(remainder(atan2(dx, dy) * 180 / M_PI - heading, 360));
                if (off > 90) {
                    against = 1;
                    off = 180 - off;
                }
                if (off > 50 || (against && (flags & ONEWAY)))
                    continue;
                cost += off * 0.4;
            }
            if (cls == SERVICE)
                cost += 10;
            if (name[0] && previous && !strcmp(name, previous))
                cost -= 8;
            if (!found || cost < match->cost) {
                found = 1;
                match->road = road;
                strcpy(match->name, name);
                match->limit = against ? back : fwd;
                match->distance = dist;
                match->cost = cost;
            }
        }
    }
    return found;
}
