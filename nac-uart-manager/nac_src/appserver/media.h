/* What the car is playing, for GET media.json (ANDROID_AUTO.md, "Media:
 * the active source and Android Auto's track"). A thread listens on the system
 * bus to two of the NAC's own services:
 *
 *   the audio manager (GENIVI, com.contiautomotive.Multimedia.AudioManager,
 *   org.genivi.audiomanager.CommandInterface): which source plays on the
 *   main sink. At start GetListMainSources (the names: 1 SRC_RADIO,
 *   39 SRC_AAP_MEDIA, 50 SRC_BT_STREAMING_STEREO, ...), GetListMainSinks
 *   (SINK_MAIN_INTERN) and GetListMainConnections (the connections now), then
 *   the signals NewMainConnection, MainConnectionStateChanged (2 connected)
 *   and RemovedMainConnection;
 *
 *   the Android Auto service (com.contiautomotive.AAPService): Media.
 *   newPlaybackMetadata (song, album, artist, cover art path, playlist,
 *   duration, rating; once per track), Media.newPlaybackStatus (state 1
 *   playing, 3 paused; the app; position; shuffle, repeat; every second while
 *   playing), ResourceSynchronization.newAudioStatus (stream 3, media: 1
 *   active, 2 not) and CEDevice.newConnectionState.
 *
 * Reply data (unknown values are null):
 *   {"source":{"id":39,"name":"SRC_AAP_MEDIA","androidAuto":true}|null,
 *    "androidAuto":{"connectionState":N,"audioActive":B,
 *      "playing":B,"state":N,"app":"...","positionSec":N,"shuffle":B,
 *      "repeat":B,"repeatOne":B,"statusAgeMs":N,
 *      "song":"...","artist":"...","album":"...","playlist":"...",
 *      "durationSec":N,"art":"/tmp/androidauto/media/....png",
 *      "metadataAgeMs":N}}
 * source is the source connected to the main sink. The track details are
 * the Android Auto service's latest: after a restart of nac-appserver they
 * come with the next track (status: within a second while playing). */
#ifndef APPSERVER_MEDIA_H
#define APPSERVER_MEDIA_H

#include <stdint.h>

#include "../dbusmon/wire.h"

/* Starts the listener thread (reconnects every MEDIA_RETRY_MS when the bus or
 * the audio manager isn't there). */
#define MEDIA_RETRY_MS 5000
void media_start(void);

/* One signal from the bus; also used by the tests. 1 when it was taken. */
int media_signal(const struct dbus_message *m, uint32_t now_ms);

/* The replies of GetListMainSources / GetListMainSinks /
 * GetListMainConnections (body "na(...)"); 1 when read. */
int media_sources(const struct dbus_message *reply);
int media_sinks(const struct dbus_message *reply);
int media_connections(const struct dbus_message *reply);

/* The reply to GET media.json, {"ok":true,"data":{...}}; malloc'd. */
char *media_reply(uint32_t now_ms);

/* The reply to GET mediaart.json: the cover in media.json's "art", base64:
 *   {"ok":true,"data":{"art":"/tmp/androidauto/media/AAP_IMG_<n>.png",
 *    "type":"image/png","width":256,"height":256,"bytes":B,"png":"<base64>"}}
 * "png":null when there is none, it is gone (the service deletes a track's
 * covers at the next track), isn't a PNG or isn't a file straight in dir
 * (NULL: MEDIA_ART_DIR). The web app fetches it when media.json's art
 * changes and checks "art". malloc'd. */
#define MEDIA_ART_DIR "/tmp/androidauto/media"
#define MEDIA_ART_MAX (512 * 1024)
char *media_art_reply(const char *dir);

/* For the MATT sender (cluster.c): whether Android Auto is the source on the
 * main sink, and its latest track (metadata 0: none since the start). */
#define MEDIA_TEXT 256
struct media_now {
    int android_auto;
    int metadata;
    char song[MEDIA_TEXT], artist[MEDIA_TEXT], album[MEDIA_TEXT];
};
void media_now(struct media_now *out);

/* Forget everything (tests). */
void media_reset(void);

#endif
