/*
 * nac-liveview: the NAC side of nac_manager.liveview (live view and remote
 * touch). Run over an SSH session; reads one request per line on stdin:
 *
 *   info FB                 -> "INFO <width> <height> <bpp> <stride> <tile w> <tile h>"
 *   frame FB BITS WAIT IVL  -> the tiles that changed since the last answer, then
 *                              "END <rounds> <busy ms> <y offset>". Each tile:
 *                              "T <col> <row> <xor> <n>\n" + n bytes raw deflate of
 *                              the tile as RGB, top-down, BITS bits per colour (the
 *                              rest zero). xor 1: the bytes are XORed with what was
 *                              sent for that tile before. With nothing changed it
 *                              looks again every IVL ms, for up to WAIT ms.
 *   reset                   -> forget what was sent (the next frame sends every
 *                              tile that isn't black): "OK"
 *   touch N [DEV]           -> the next N bytes (struct input_event records) are
 *                              written in one write to the touchscreen (DEV 0, the
 *                              default: what the compositor reads) or to the global
 *                              gestures device (DEV 1: multi-finger taps, read by
 *                              the HMI): "OK"/"ERR"
 *   quit                    -> exit (also on end of input)
 *
 * The PC starts with a black picture and applies the tiles, so it always holds
 * exactly what this program thinks it sent.
 *
 * Cheap when nothing changes: a round reads every 4th row (a different one
 * each round), and only reads and compares whole tile rows where a sampled
 * row differs; the work is spread over 4 threads (the NAC has 4 cores).
 *
 *   nac-liveview [-f fb device pattern] [-e touch device] [-E gestures device]
 *                [-g W,H,BPP,STRIDE -p pan file]
 *
 * -g and -p are for tests with a plain file instead of a framebuffer.
 */

#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#include "deflate.h"

#ifndef VERSION
#define VERSION "dev"
#endif

#define TW 128
#define TH 48
#define WORKERS 4
#define SAMPLE 4 /* a round reads every SAMPLE-th row */
#define CHAIN 16
#define MAX_TOUCH 4096

static const char *fb_pattern = "/dev/fb%d";
static const char *touch_dev[2] = {"/dev/input/event0",  /* localgestures0 */
                                   "/dev/input/event1"}; /* globalgestures0 */
static const char *pan_file; /* test mode */
static int fake_w, fake_h, fake_bpp, fake_stride;

struct screen {
    int index, fd;
    int w, h, bpp, stride, yoffset;
    int cols, rows;
    unsigned char mask; /* colour bits kept */
    int full;           /* compare everything in the next round */
    unsigned round;
    unsigned char *sent; /* w * h * 3, what the PC has */
};

static struct screen scr = {.index = -1, .fd = -1};
static pthread_mutex_t out_lock = PTHREAD_MUTEX_INITIALIZER;

struct worker {
    pthread_t thread;
    int id;
    unsigned char *raw;   /* TH rows of the framebuffer */
    unsigned char *rgb;   /* the same rows as RGB */
    unsigned char *tile;  /* one tile to compress */
    unsigned char *zout;
    struct deflate_ctx *z;
    int tiles;            /* sent in this round */
    int failed;
};

static struct worker workers[WORKERS];

static long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static void write_all(const void *p, size_t n)
{
    const char *c = p;
    while (n > 0) {
        ssize_t k = write(1, c, n);
        if (k < 0 && errno == EINTR)
            continue;
        if (k <= 0)
            exit(1); /* the PC went away */
        c += k;
        n -= (size_t)k;
    }
}

static void reply(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void reply(const char *fmt, ...)
{
    char line[256];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    if (n < 0)
        return;
    if ((size_t)n >= sizeof line)
        n = sizeof line - 1;
    pthread_mutex_lock(&out_lock);
    write_all(line, (size_t)n);
    pthread_mutex_unlock(&out_lock);
}

static int read_yoffset(void)
{
    if (pan_file) {
        FILE *f = fopen(pan_file, "r");
        int x = 0, y = 0;
        if (f) {
            if (fscanf(f, "%d,%d", &x, &y) != 2)
                y = 0;
            fclose(f);
        }
        return y;
    }
    struct fb_var_screeninfo v;
    if (ioctl(scr.fd, FBIOGET_VSCREENINFO, &v) < 0)
        return 0;
    return (int)v.yoffset;
}

static void free_workers(void)
{
    for (int i = 0; i < WORKERS; i++) {
        free(workers[i].raw);
        free(workers[i].rgb);
        free(workers[i].tile);
        free(workers[i].zout);
        deflate_free(workers[i].z);
        memset(&workers[i], 0, sizeof workers[i]);
    }
}

/* Opens framebuffer *index* (once; again only for another index). */
static int open_screen(int index)
{
    if (scr.index == index)
        return 0;
    if (scr.fd >= 0)
        close(scr.fd);
    free(scr.sent);
    free_workers();
    memset(&scr, 0, sizeof scr);
    scr.index = -1;
    char path[64];
    snprintf(path, sizeof path, fb_pattern, index);
    scr.fd = open(path, O_RDONLY);
    if (scr.fd < 0)
        return -1;
    if (fake_w) {
        scr.w = fake_w, scr.h = fake_h, scr.bpp = fake_bpp, scr.stride = fake_stride;
    } else {
        struct fb_var_screeninfo v;
        struct fb_fix_screeninfo f;
        if (ioctl(scr.fd, FBIOGET_VSCREENINFO, &v) < 0 || ioctl(scr.fd, FBIOGET_FSCREENINFO, &f) < 0)
            goto fail;
        scr.w = (int)v.xres, scr.h = (int)v.yres, scr.bpp = (int)v.bits_per_pixel;
        scr.stride = (int)f.line_length;
    }
    if ((scr.bpp != 32 && scr.bpp != 16) || scr.w <= 0 || scr.h <= 0 || scr.stride < scr.w * scr.bpp / 8)
        goto fail;
    scr.cols = (scr.w + TW - 1) / TW;
    scr.rows = (scr.h + TH - 1) / TH;
    scr.sent = calloc((size_t)scr.w * scr.h, 3);
    if (!scr.sent)
        goto fail;
    for (int i = 0; i < WORKERS; i++) {
        struct worker *w = &workers[i];
        w->id = i;
        w->raw = malloc((size_t)scr.stride * TH);
        w->rgb = malloc((size_t)scr.w * TH * 3);
        w->tile = malloc(TW * TH * 3);
        w->zout = malloc(TW * TH * 3 + 64);
        w->z = deflate_new(CHAIN);
        if (!w->raw || !w->rgb || !w->tile || !w->zout || !w->z)
            goto fail;
    }
    scr.mask = 0xff;
    scr.full = 1;
    scr.index = index;
    return 0;
fail:
    close(scr.fd);
    scr.fd = -1;
    free(scr.sent);
    scr.sent = NULL;
    free_workers();
    return -1;
}

/* Framebuffer rows (bytes as read) -> RGB, with only the kept colour bits. */
static void to_rgb(const unsigned char *raw, unsigned char *rgb, int pixels)
{
    unsigned char m = scr.mask;
    if (scr.bpp == 32) { /* little-endian XRGB8888: B, G, R, X */
        for (int i = 0; i < pixels; i++, raw += 4, rgb += 3) {
            rgb[0] = raw[2] & m;
            rgb[1] = raw[1] & m;
            rgb[2] = raw[0] & m;
        }
    } else { /* RGB565, little-endian */
        for (int i = 0; i < pixels; i++, raw += 2, rgb += 3) {
            unsigned v = raw[0] | raw[1] << 8;
            unsigned r = v >> 11, g = (v >> 5) & 63, b = v & 31;
            rgb[0] = (unsigned char)((r << 3 | r >> 2) & m);
            rgb[1] = (unsigned char)((g << 2 | g >> 4) & m);
            rgb[2] = (unsigned char)((b << 3 | b >> 2) & m);
        }
    }
}

static int read_rows(unsigned char *buf, int first, int count)
{
    size_t len = (size_t)scr.stride * count;
    off_t off = (off_t)(scr.yoffset + first) * scr.stride;
    size_t got = 0;
    while (got < len) {
        ssize_t k = pread(scr.fd, buf + got, len - got, off + (off_t)got);
        if (k < 0 && errno == EINTR)
            continue;
        if (k <= 0)
            return -1;
        got += (size_t)k;
    }
    return 0;
}

/* Compares, and sends if changed, every tile of tile row r (its rows are in w->rgb). */
static void send_tiles(struct worker *w, int r)
{
    int y0 = r * TH, th = scr.h - y0 < TH ? scr.h - y0 : TH;
    size_t row_len = (size_t)scr.w * 3;
    for (int c = 0; c < scr.cols; c++) {
        int x0 = c * TW, tw = scr.w - x0 < TW ? scr.w - x0 : TW;
        int changed = 0;
        for (int y = 0; y < th; y++) {
            const unsigned char *n = w->rgb + y * row_len + x0 * 3;
            const unsigned char *o = scr.sent + (y0 + y) * row_len + x0 * 3;
            if (memcmp(n, o, (size_t)tw * 3) == 0)
                continue;
            for (int x = 0; x < tw; x++)
                changed += n[3 * x] != o[3 * x] || n[3 * x + 1] != o[3 * x + 1] || n[3 * x + 2] != o[3 * x + 2];
        }
        if (!changed)
            continue;
        /* mostly unchanged: send the XOR with the old tile (zeros where unchanged) */
        int xor = changed * 10 < tw * th * 6;
        unsigned char *t = w->tile;
        for (int y = 0; y < th; y++) {
            unsigned char *n = w->rgb + y * row_len + x0 * 3;
            unsigned char *o = scr.sent + (y0 + y) * row_len + x0 * 3;
            if (xor)
                for (int k = 0; k < tw * 3; k++)
                    t[k] = n[k] ^ o[k];
            else
                memcpy(t, n, (size_t)tw * 3);
            memcpy(o, n, (size_t)tw * 3);
            t += tw * 3;
        }
        size_t n = deflate_raw(w->z, w->tile, (size_t)tw * th * 3, w->zout, TW * TH * 3 + 64);
        if (!n) {
            w->failed = 1;
            continue;
        }
        char head[64];
        int hl = snprintf(head, sizeof head, "T %d %d %d %zu\n", c, r, xor, n);
        pthread_mutex_lock(&out_lock);
        write_all(head, (size_t)hl);
        write_all(w->zout, n);
        pthread_mutex_unlock(&out_lock);
        w->tiles++;
    }
}

static void *work(void *arg)
{
    struct worker *w = arg;
    int phase = (int)(scr.round % SAMPLE);
    size_t row_len = (size_t)scr.w * 3;
    for (int r = w->id; r < scr.rows; r += WORKERS) {
        int y0 = r * TH, th = scr.h - y0 < TH ? scr.h - y0 : TH;
        int dirty = scr.full;
        for (int y = 0; !dirty && y < th; y++) {
            if ((y0 + y) % SAMPLE != phase)
                continue;
            if (read_rows(w->raw, y0 + y, 1) < 0) {
                w->failed = 1;
                return NULL;
            }
            to_rgb(w->raw, w->rgb, scr.w);
            dirty = memcmp(w->rgb, scr.sent + (y0 + y) * row_len, row_len) != 0;
        }
        if (!dirty)
            continue;
        if (read_rows(w->raw, y0, th) < 0) {
            w->failed = 1;
            return NULL;
        }
        for (int y = 0; y < th; y++)
            to_rgb(w->raw + (size_t)y * scr.stride, w->rgb + y * row_len, scr.w);
        send_tiles(w, r);
    }
    return NULL;
}

/* One round over the whole screen; returns the number of tiles sent, -1 on error. */
static int round_once(void)
{
    scr.yoffset = read_yoffset();
    int started = 0, tiles = 0, failed = 0;
    for (int i = 0; i < WORKERS; i++) {
        workers[i].tiles = 0;
        workers[i].failed = 0;
        if (pthread_create(&workers[i].thread, NULL, work, &workers[i]) == 0)
            started |= 1 << i;
        else
            work(&workers[i]);
    }
    for (int i = 0; i < WORKERS; i++) {
        if (started & (1 << i))
            pthread_join(workers[i].thread, NULL);
        tiles += workers[i].tiles;
        failed |= workers[i].failed;
    }
    scr.round++;
    scr.full = 0;
    return failed ? -1 : tiles;
}

static void do_frame(int index, int bits, int wait_ms, int interval_ms)
{
    if (open_screen(index) < 0) {
        reply("ERR cannot open framebuffer %d: %s\n", index, strerror(errno));
        return;
    }
    if (bits < 1 || bits > 8)
        bits = 8;
    unsigned char mask = (unsigned char)(0xff << (8 - bits));
    if (mask != scr.mask) { /* other colour depth: everything again */
        scr.mask = mask;
        memset(scr.sent, 0, (size_t)scr.w * scr.h * 3);
        scr.full = 1;
    }
    if (interval_ms < 10)
        interval_ms = 10;
    long start = now_ms(), busy = 0;
    int rounds = 0;
    for (;;) {
        long t0 = now_ms();
        int sent = round_once();
        busy += now_ms() - t0;
        rounds++;
        if (sent < 0) {
            reply("ERR reading the framebuffer failed\n");
            return;
        }
        if (sent > 0 || now_ms() - start + interval_ms > wait_ms)
            break;
        usleep((useconds_t)interval_ms * 1000);
    }
    reply("END %d %ld %d\n", rounds, busy, scr.yoffset);
}

static void do_touch(FILE *in, int n, int dev)
{
    static int fds[2] = {-1, -1};
    unsigned char buf[MAX_TOUCH];
    if (n <= 0 || n > MAX_TOUCH || fread(buf, 1, (size_t)n, in) != (size_t)n) {
        reply("ERR bad touch request\n");
        return;
    }
    if (dev != 0 && dev != 1) {
        reply("ERR bad touch device %d\n", dev);
        return;
    }
    if (fds[dev] < 0)
        fds[dev] = open(touch_dev[dev], O_WRONLY | O_APPEND);
    if (fds[dev] >= 0 && write(fds[dev], buf, (size_t)n) == n)
        reply("OK\n");
    else
        reply("ERR %s: %s\n", touch_dev[dev], strerror(errno));
}

static void usage(void)
{
    fprintf(stderr, "nac-liveview %s: usage: nac-liveview [-f fb pattern] [-e touch device] [-E gestures device] "
                    "[-g W,H,BPP,STRIDE -p pan file]\n", VERSION);
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "-f") == 0 && i + 1 < argc)
            fb_pattern = argv[++i];
        else if (strcmp(argv[i], "-e") == 0 && i + 1 < argc)
            touch_dev[0] = argv[++i];
        else if (strcmp(argv[i], "-E") == 0 && i + 1 < argc)
            touch_dev[1] = argv[++i];
        else if (strcmp(argv[i], "-p") == 0 && i + 1 < argc)
            pan_file = argv[++i];
        else if (strcmp(argv[i], "-g") == 0 && i + 1 < argc &&
                 sscanf(argv[i + 1], "%d,%d,%d,%d", &fake_w, &fake_h, &fake_bpp, &fake_stride) == 4)
            i++;
        else if (strcmp(argv[i], "-V") == 0) {
            printf("nac-liveview %s\n", VERSION);
            return 0;
        } else {
            usage();
            return 2;
        }
    }
    signal(SIGPIPE, SIG_IGN);
    char line[256];
    while (fgets(line, sizeof line, stdin)) {
        char cmd[16] = "";
        int a = 0, b = 8, c = 0, d = 50;
        int got = sscanf(line, "%15s %d %d %d %d", cmd, &a, &b, &c, &d);
        if (got < 1)
            continue;
        if (strcmp(cmd, "frame") == 0 && got >= 2) {
            do_frame(a, b, c, d);
        } else if (strcmp(cmd, "info") == 0 && got >= 2) {
            if (open_screen(a) < 0)
                reply("ERR cannot open framebuffer %d: %s\n", a, strerror(errno));
            else
                reply("INFO %d %d %d %d %d %d\n", scr.w, scr.h, scr.bpp, scr.stride, TW, TH);
        } else if (strcmp(cmd, "reset") == 0) {
            if (scr.sent)
                memset(scr.sent, 0, (size_t)scr.w * scr.h * 3);
            scr.full = 1;
            reply("OK\n");
        } else if (strcmp(cmd, "touch") == 0 && got >= 2) {
            do_touch(stdin, a, got >= 3 ? b : 0);
        } else if (strcmp(cmd, "quit") == 0) {
            break;
        } else {
            reply("ERR unknown request\n");
        }
    }
    return 0;
}
