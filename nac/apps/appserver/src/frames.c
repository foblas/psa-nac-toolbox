#include "frames.h"

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

struct frame {
    unsigned long seq;
    uint32_t id;
    uint32_t ms;
    uint8_t len;
    uint8_t data[8];
};

static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static struct frame ring[FRAMES_RING];
static struct frame latest[FRAMES_IDS];
static int nlatest;
static unsigned long seq;  /* of the last frame; ring[seq % FRAMES_RING] */
static unsigned long run;  /* this run of the service: its start time and pid */

static void set_run(void)
{
    if (!run)
        run = ((unsigned long)time(NULL) * 1000003ul + (unsigned long)getpid()) % 1000000000ul + 1;
}

void frames_feed(uint32_t id, const uint8_t *data, int len, uint32_t now_ms)
{
    if (len < 0)
        len = 0;
    if (len > 8)
        len = 8;
    pthread_mutex_lock(&lock);
    set_run();
    struct frame f = {.seq = ++seq, .id = id, .ms = now_ms, .len = (uint8_t)len};
    memcpy(f.data, data, (size_t)len);
    ring[f.seq % FRAMES_RING] = f;
    int i = 0;
    while (i < nlatest && latest[i].id != id)
        i++;
    if (i < nlatest || nlatest < FRAMES_IDS) {
        if (i == nlatest)
            nlatest++;
        latest[i] = f;
    }
    pthread_mutex_unlock(&lock);
}

/* ["0F6","3C...",123] */
static size_t put_frame(char *out, const struct frame *f, uint32_t now_ms)
{
    size_t n = (size_t)sprintf(out, "[\"%03X\",\"", (unsigned)f->id);
    for (int i = 0; i < f->len; i++)
        n += (size_t)sprintf(out + n, "%02X", f->data[i]);
    n += (size_t)sprintf(out + n, "\",%u]", (unsigned)(now_ms - f->ms));
    return n;
}

char *frames_reply(unsigned long since, unsigned long since_run, uint32_t now_ms)
{
    pthread_mutex_lock(&lock);
    set_run();
    /* the ring holds seq - FRAMES_RING + 1 .. seq */
    int snapshot = since_run != run || since == 0 || since > seq || seq - since > FRAMES_RING;
    int count = snapshot ? nlatest : (int)(seq - since);
    char *out = malloc(128 + (size_t)count * 48);
    if (out) {
        size_t n = (size_t)sprintf(out, "{\"ok\":true,\"data\":{\"protocol\":\"AEE2010\",\"run\":%lu,\"seq\":%lu,"
                                        "\"snapshot\":%s,\"frames\":[", run, seq, snapshot ? "true" : "false");
        for (int i = 0; i < count; i++) {
            if (i)
                out[n++] = ',';
            n += put_frame(out + n, snapshot ? &latest[i] : &ring[(since + 1 + (unsigned long)i) % FRAMES_RING],
                           now_ms);
        }
        strcpy(out + n, "]}}");
    }
    pthread_mutex_unlock(&lock);
    return out;
}
