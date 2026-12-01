/* Unit tests for media.c: signals and list replies as the bench capture had
 * them (ANDROID_AUTO.md, "Media"), and the media.json reply. Built natively. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "media.h"

static int failures;
#define S(x) ((x) ? (x) : "(null)")
#define CHECK(cond, ...) do { if (!(cond)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); \
                              printf(__VA_ARGS__); printf("\n"); } } while (0)

/* ---- building bodies ---------------------------------------------------- */

static struct dbus_buffer body;

static void raw(const void *p, size_t n)
{
    memcpy(body.data + body.size, p, n);
    body.size += n;
}
static void q(unsigned v)
{
    dbus_pad(&body, 2);
    unsigned char b[2] = {(unsigned char)v, (unsigned char)(v >> 8)};
    raw(b, 2);
}
static void u(unsigned v) { dbus_put_u32(&body, v); }
static void s(const char *v) { dbus_put_string(&body, v); }
static void st(void) { dbus_pad(&body, 8); }

static struct dbus_message msg(const char *iface, const char *member, const char *sig)
{
    struct dbus_message m;
    memset(&m, 0, sizeof m);
    m.type = 4;
    snprintf(m.interface, sizeof m.interface, "%s", iface);
    snprintf(m.member, sizeof m.member, "%s", member);
    snprintf(m.signature, sizeof m.signature, "%s", sig);
    m.body = (struct rd){.d = body.data, .n = body.size};
    return m;
}

static void start(void) { memset(&body, 0, sizeof body); }

/* "na(" + n elements, its array length patched once the elements are in */
static size_t list_start(void)
{
    start();
    q(0);              /* the result: E_OK */
    u(0);              /* the array's length */
    size_t at = body.size - 4;
    dbus_pad(&body, 8);
    return at;
}
static void list_end(size_t at)
{
    size_t first = (at + 4 + 7) & ~(size_t)7;
    dbus_set_u32(&body, at, (uint32_t)(body.size - first));
}

#define AM "org.genivi.audiomanager.CommandInterface"
#define AAP "com.contiautomotive.AAPService"

int main(void)
{
    char *r = media_reply(1000);
    CHECK(r && strstr(r, "\"source\":null") && strstr(r, "\"connectionState\":null") &&
          strstr(r, "\"song\":null") && strstr(r, "\"playing\":null"), "nothing yet: %s", S(r));
    free(r);

    /* GetListMainSources: (q id, s name, (n n) availability, q class) */
    size_t at = list_start();
    st(); q(1); s("SRC_RADIO"); st(); q(2); q(0); q(1);
    st(); q(39); s("SRC_AAP_MEDIA"); st(); q(2); q(1); q(3);
    st(); q(50); s("SRC_BT_STREAMING_STEREO"); st(); q(2); q(0); q(2);
    list_end(at);
    struct dbus_message m = msg(AM, "GetListMainSources", "na(qs(nn)q)");
    m.type = 2;
    CHECK(media_sources(&m) == 1, "sources read");

    /* GetListMainSinks: (q id, s name, (n n), n volume, n mute, q class) */
    at = list_start();
    st(); q(16); s("SINK_SOUNDGEN_MIX"); st(); q(2); q(0); q(10); q(1); q(1);
    st(); q(1); s("SINK_MAIN_INTERN"); st(); q(2); q(0); q(10); q(1); q(1);
    list_end(at);
    m = msg(AM, "GetListMainSinks", "na(qs(nn)nnq)");
    CHECK(media_sinks(&m) == 1, "sinks read");

    /* GetListMainConnections: (q id, q source, q sink, n delay, n state); the radio on the
     * main sink, the beep on the mix sink (bench: 27 1 1 0 2 and 2 22 16 0 2) */
    at = list_start();
    st(); q(27); q(1); q(1); q(0); q(2);
    st(); q(2); q(22); q(16); q(0); q(2);
    list_end(at);
    m = msg(AM, "GetListMainConnections", "na(qqqnn)");
    CHECK(media_connections(&m) == 1, "connections read");
    r = media_reply(1000);
    CHECK(r && strstr(r, "\"source\":{\"id\":1,\"name\":\"SRC_RADIO\",\"androidAuto\":false}"), "the radio: %s", S(r));
    free(r);

    /* switched to Android Auto: the bench's order of signals */
    start(); st(); q(28); q(39); q(1); q(0); q(1);
    m = msg(AM, "NewMainConnection", "(qqqnn)");
    CHECK(media_signal(&m, 2000) == 1, "NewMainConnection");
    start(); q(28); q(1);
    m = msg(AM, "MainConnectionStateChanged", "qn");
    media_signal(&m, 2000);
    r = media_reply(2000);
    CHECK(r && strstr(r, "\"id\":1,"), "still the radio while connecting: %s", S(r));
    free(r);
    start(); q(27); q(3);
    m = msg(AM, "MainConnectionStateChanged", "qn");
    media_signal(&m, 2000);
    start(); q(27); q(4);
    media_signal(&m, 2000);
    start(); q(27);
    m = msg(AM, "RemovedMainConnection", "q");
    CHECK(media_signal(&m, 2000) == 1, "RemovedMainConnection");
    start(); q(28); q(2);
    m = msg(AM, "MainConnectionStateChanged", "qn");
    media_signal(&m, 2000);
    r = media_reply(2000);
    CHECK(r && strstr(r, "\"source\":{\"id\":39,\"name\":\"SRC_AAP_MEDIA\",\"androidAuto\":true}"),
          "Android Auto: %s", S(r));
    free(r);

    /* Android Auto's own signals */
    start(); s("AAP_DEVICE_usb:///dev/bus/usb/001/075"); u(3); u(2); u(1);
    m = msg(AAP ".ResourceSynchronization", "newAudioStatus", "siii");
    CHECK(media_signal(&m, 2100) == 1, "newAudioStatus");
    start(); s("AAP_DEVICE_usb:///dev/bus/usb/001/075"); u(1); u(2); u(0);
    m = msg(AAP ".CEDevice", "newConnectionState", "siii");
    media_signal(&m, 2100);
    start(); s(""); s("Ma \"ünnepel\" a\\b"); s("Lenn A Délibábos Hortobágyon"); s("Kredenc");
    s("/tmp/androidauto/media/AAP_IMG_1796085498.png"); s(""); u(291); u(0);
    m = msg(AAP ".Media", "newPlaybackMetadata", "ssssssuu");
    CHECK(media_signal(&m, 2200) == 1, "newPlaybackMetadata");
    start(); s(""); u(1); s("AIMP"); u(5); u(0); u(1); u(0);
    m = msg(AAP ".Media", "newPlaybackStatus", "sisubbb");
    CHECK(media_signal(&m, 2500) == 1, "newPlaybackStatus");
    r = media_reply(3000);
    CHECK(r && strstr(r, "\"connectionState\":2,\"audioActive\":true,\"playing\":true,\"state\":1,\"app\":\"AIMP\","
                         "\"positionSec\":5,\"shuffle\":false,\"repeat\":true,\"repeatOne\":false,\"statusAgeMs\":500"),
          "status: %s", S(r));
    CHECK(r && strstr(r, "\"song\":\"Ma \\\"ünnepel\\\" a\\\\b\",\"artist\":\"Kredenc\","
                         "\"album\":\"Lenn A Délibábos Hortobágyon\",\"playlist\":null,\"durationSec\":291,"
                         "\"art\":\"/tmp/androidauto/media/AAP_IMG_1796085498.png\",\"metadataAgeMs\":800"),
          "metadata, UTF-8 kept, quotes escaped: %s", S(r));
    free(r);

    /* paused; then the radio again (AA's media stream inactive) */
    start(); s(""); u(3); s("AIMP"); u(4); u(0); u(0); u(0);
    m = msg(AAP ".Media", "newPlaybackStatus", "sisubbb");
    media_signal(&m, 4000);
    start(); s("dev"); u(3); u(2); u(2);
    m = msg(AAP ".ResourceSynchronization", "newAudioStatus", "siii");
    media_signal(&m, 4000);
    r = media_reply(4000);
    CHECK(r && strstr(r, "\"audioActive\":false,\"playing\":false,\"state\":3"), "paused: %s", S(r));
    free(r);

    /* anything else, or a body that doesn't match its signature: not taken */
    start(); s("x");
    m = msg(AAP ".Media", "newPlaybackStatus", "sisubbb");
    CHECK(media_signal(&m, 5000) == 0, "short body ignored");
    start(); u(1);
    m = msg("org.example.Other", "Something", "u");
    CHECK(media_signal(&m, 5000) == 0, "other interface ignored");
    start(); q(1);
    m = msg(AM, "GetListMainSources", "na(qs(nn)q)");
    CHECK(media_sources(&m) == 0, "an error result isn't a list");

    /* mediaart.json: the cover named in the latest metadata, only straight in the directory */
    char dir[] = "/tmp/test_media_XXXXXX";
    CHECK(mkdtemp(dir) != NULL, "mkdtemp");
    char path[128], other[160];
    snprintf(path, sizeof path, "%s/AAP_IMG_1.png", dir);
    static const unsigned char png[26] = {0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n', 0, 0, 0, 13,
                                          'I', 'H', 'D', 'R', 0, 0, 1, 0, 0, 0, 0, 0x80, 8, 2};
    FILE *f = fopen(path, "wb");
    fwrite(png, 1, sizeof png, f);
    fclose(f);
    snprintf(other, sizeof other, "%s/notpng.png", dir);
    f = fopen(other, "wb");
    fputs("GIF89a, not a PNG at all", f);
    fclose(f);

    struct { const char *art; int png; } arts[] = {
        {path, 1}, {other, 0}, {"/etc/passwd", 0}, {"", 0},
    };
    char missing[160], up[160], sub[160];
    snprintf(missing, sizeof missing, "%s/AAP_IMG_2.png", dir);
    snprintf(up, sizeof up, "%s/../%s/AAP_IMG_1.png", dir, dir + 5);
    snprintf(sub, sizeof sub, "%s/x/AAP_IMG_1.png", dir);
    for (unsigned i = 0; i < 7; i++) {
        const char *art = i < 4 ? arts[i].art : i == 4 ? missing : i == 5 ? up : sub;
        int want = i < 4 && arts[i].png;
        start(); s(""); s("Song"); s("Album"); s("Artist"); s(art); s(""); u(1); u(0);
        m = msg(AAP ".Media", "newPlaybackMetadata", "ssssssuu");
        media_signal(&m, 7000);
        r = media_art_reply(dir);
        if (want)
            CHECK(r && strstr(r, "\"type\":\"image/png\",\"width\":256,\"height\":128,\"bytes\":26,"
                                 "\"png\":\"iVBORw0KGgoAAAANSUhEUgAAAQAAAACACAI=\"}}") &&
                  strstr(r, path), "cover %u: %s", i, S(r));
        else
            CHECK(r && strstr(r, "\"png\":null}}") && !strstr(r, "\"type\""), "no cover %u (%s): %s", i, art, S(r));
        free(r);
    }
    remove(path);
    remove(other);
    rmdir(dir);

    media_reset();
    r = media_art_reply(NULL);
    CHECK(r && !strcmp(r, "{\"ok\":true,\"data\":{\"art\":null,\"png\":null}}"), "no metadata: %s", S(r));
    free(r);
    r = media_reply(6000);
    CHECK(r && strstr(r, "\"source\":null"), "reset: %s", S(r));
    free(r);

    if (failures) {
        printf("%d media test(s) failed\n", failures);
        return 1;
    }
    printf("media tests passed\n");
    return 0;
}
