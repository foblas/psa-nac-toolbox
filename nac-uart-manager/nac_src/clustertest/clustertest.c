/* nac-clustertest: send one media (0x328) frame to the instrument cluster
 * (MATT) with an arbitrary text at a chosen signal-ID offset. A manual test
 * tool for the cluster export (SENSOR_INJECT_44.md): it uses the same frame
 * the appserver's Android Auto track does (cluster_media_text and
 * cluster_media_body), so a text that shows here will show from the appserver
 * too. The MATT shows it only while Android Auto is the NAC's audio source.
 *
 *   nac-clustertest --offset N --text "Title" [--artist "Artist"]
 *
 * offset: added to the media base (1069) and the text ID (1078). 0 for the
 * 42.x firmware family, 15 for 44.07.05.22. When the cluster stops showing the
 * track after a firmware update, try offsets here until the text appears, then
 * set it as CLUSTER_OFFSET in etc/aanav.conf (see SENSOR_INJECT_44.md,
 * "Deriving the offset for a NEW firmware").
 * text, artist: sent as "Title - Artist", fitted to what the MATT shows.
 *
 * Prints the resulting IDs and text and whether setSignals accepted the frame,
 * or why not (which step failed: connecting, no reply, or SensorFramework's
 * error). Accepted means SensorFramework took the values - on 42.x other
 * offsets are accepted too, as other signals; whether the MATT shows them is
 * what you are testing by eye. Exit 0 on accepted, 1 on failed, 2 on bad
 * usage. */
#include "../appserver/cluster.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void usage(const char *prog)
{
    fprintf(stderr, "usage: %s --offset N --text \"title\" [--artist \"artist\"]\n", prog);
}

int main(int argc, char **argv)
{
    int offset = 0;
    const char *text = NULL, *artist = "";
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--offset") && i + 1 < argc)
            offset = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--text") && i + 1 < argc)
            text = argv[++i];
        else if (!strcmp(argv[i], "--artist") && i + 1 < argc)
            artist = argv[++i];
        else {
            usage(argv[0]);
            return 2;
        }
    }
    if (!text) {
        usage(argv[0]);
        return 2;
    }

    unsigned char shown[CLUSTER_MEDIA_TEXT];
    size_t len = cluster_media_text(text, artist, shown);
    int rc = cluster_test_inject(offset, text, artist);
    printf("nac-clustertest: offset %+d (media base %d, text ID %d), text \"%.*s\" -> setSignals %s%s%s\n",
           offset, 1069 + offset, 1078 + offset, (int)len, (const char *)shown,
           rc == 0 ? "ACCEPTED" : "FAILED", rc == 0 ? "" : ": ", rc == 0 ? "" : cluster_last_error());
    return rc == 0 ? 0 : 1;
}
