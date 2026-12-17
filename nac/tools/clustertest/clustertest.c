/* nac-clustertest: send one media (0x328) frame to the instrument cluster
 * (MATT) with an arbitrary text at a chosen signal-ID offset. A manual test
 * tool for the cluster export (SENSOR_INJECT_44.md): it uses the same frame
 * the appserver's Android Auto track does (cluster_media_text and
 * cluster_media_body), so a text that shows here will show from the appserver
 * too. The MATT shows it only while Android Auto is the NAC's audio source.
 *
 *   nac-clustertest --offset N --text "Title" [--artist "Artist"]
 *   nac-clustertest --offset N --picto P --meters M [--street "Name"] [--bar B]
 *                   [--junction S] [--lanes L]
 *
 * The second form sends a next turn instead, as the Android Auto sender does
 * (0x169 with pictogram P and the distance, then the street name in 0x229);
 * --bar B shows the zoom pop-up instead of the street, with B of its 8
 * countdown segments lit; --junction S (1-15) draws it from the segments as
 * TomTom does (S an arrow, 4 right, 12 left; straight on plain) instead of
 * the fixed pictogram. --lanes L adds the lane message (0x229
 * ID_EXPORT_NAV_LANE) after it, L as the hook writes lanes: left to right,
 * ','-separated, each lane's direction a LaneShape (1 straight, 4 left,
 * 5 right, 8/9 U-turn left/right, ...) with '*' on the lanes to take, e.g.
 * --lanes "4*,4*,1,1". --view V (0-15), --crossroad C (0-15) and --jpicto J
 * (0-3) set the lane message's JUNCTION_VIEW, CARREFOUR and PICTO_BIFURCATION
 * (the MATT's junction view picture). --takeover sends them as TomTom does while its
 * motorway junction view shows: 0x169 with no arrow or distance, the bar only in the
 * lanes. --lane-text also puts the street in the lane message's two text fields, as
 * LANE_TEXT=1 does (cluster_lane_text). --picto -1 sends "guidance ended" (and ends the lanes).
 * For trying what the MATT shows, e.g. a far turn. Don't use it while Android Auto guides (the sender would
 * overwrite it at the next change).
 *
 * offset: added to the media base (1069) and the text ID (1078), and above 0
 * the turn's IDs move by 1. Without --offset, the numbers nac-appserver uses on
 * this firmware (sigmap.h). For a firmware sigmap.c doesn't have,
 * tools/signal_numbers.py reads them from its files; without the files, try
 * offsets here until the text appears and set it as CLUSTER_OFFSET.
 * text, artist: sent as "Title - Artist", fitted to what the MATT shows.
 *
 * Prints the resulting IDs and text and whether setSignals accepted the frame,
 * or why not (which step failed: connecting, no reply, or SensorFramework's
 * error). Accepted means SensorFramework took the values - on 42.x other
 * offsets are accepted too, as other signals; whether the MATT shows them is
 * what you are testing by eye. Exit 0 on accepted, 1 on failed, 2 on bad
 * usage. */
#include "../../apps/appserver/src/cluster.h"
#include "../../apps/appserver/src/sigmap.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void usage(const char *prog)
{
    fprintf(stderr, "usage: %s [--offset N] --text \"title\" [--artist \"artist\"]\n"
                    "       %s [--offset N] --picto P --meters M [--street \"name\"] [--bar 0-8]\n"
                    "                 [--junction 1-15] [--lanes \"4*,1\"]   (P -1: guidance ended)\n"
                    "                 [--view V] [--crossroad C] [--jpicto J] [--takeover] [--lane-text]\n"
                    "       %s --sig ID=HEX[,ID=HEX...]   (raw signals, decimal IDs, no offset)\n",
            prog, prog, prog);
}

int main(int argc, char **argv)
{
    int offset = -1, picto = -2, meters = -1, bar = -1, junction = 0, view = 0, crossroad = 0, jpicto = 0, takeover = 0;
    const char *text = NULL, *artist = "", *street = "", *lanes = "", *sig = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--offset") && i + 1 < argc)
            offset = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--text") && i + 1 < argc)
            text = argv[++i];
        else if (!strcmp(argv[i], "--artist") && i + 1 < argc)
            artist = argv[++i];
        else if (!strcmp(argv[i], "--picto") && i + 1 < argc)
            picto = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--meters") && i + 1 < argc)
            meters = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--bar") && i + 1 < argc)
            bar = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--junction") && i + 1 < argc)
            junction = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--street") && i + 1 < argc)
            street = argv[++i];
        else if (!strcmp(argv[i], "--lanes") && i + 1 < argc)
            lanes = argv[++i];
        else if (!strcmp(argv[i], "--view") && i + 1 < argc)
            view = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--crossroad") && i + 1 < argc)
            crossroad = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--jpicto") && i + 1 < argc)
            jpicto = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--takeover"))
            takeover = 1;
        else if (!strcmp(argv[i], "--lane-text"))
            cluster_test_lane_text(1);
        else if (!strcmp(argv[i], "--sig") && i + 1 < argc)
            sig = argv[++i];
        else {
            usage(argv[0]);
            return 2;
        }
    }
    if (offset < 0)
        cluster_signals("/Data/mnt-wt/custom/etc/aanav.conf", SIGMAP_OS_RELEASE);  /* prints them */
    if (sig) {
        int rc = cluster_test_raw(sig);
        printf("nac-clustertest: signals %s -> setSignals %s%s%s\n", sig, rc == 0 ? "ACCEPTED" : "FAILED",
               rc == 0 ? "" : ": ", rc == 0 ? "" : cluster_last_error());
        return rc == 0 ? 0 : 1;
    }
    if (picto >= -1 && !text) {
        cluster_test_lane_view(crossroad, view, jpicto, takeover);
        int rc = cluster_test_nav(offset, picto, meters, street, bar, junction, lanes);
        if (picto < 0) {
            printf("nac-clustertest: guidance ended");
        } else {
            printf("nac-clustertest: picto %d, %d m (DISTANCE_PRECONS 0x%04X), street \"%s\"", picto, meters,
                   cluster_distance_code(meters), street);
            if (bar >= 0)
                printf(", pop-up with %d bar segments", bar);
            if (bar >= 0 && junction > 0)
                printf(", drawn as a junction, exit segment %d", junction);
            unsigned char codes[CLUSTER_LANES];
            if (cluster_lanes(lanes, codes)) {
                printf(", lanes \"%s\" (LANE_GUID", lanes);
                for (int i = 0; i < CLUSTER_LANES; i++)
                    printf(" %u", codes[i]);
                printf(")");
            }
            if (view || crossroad || jpicto)
                printf(", junction view %d, crossroad %d, junction picto %d", view, crossroad, jpicto);
            if (takeover)
                printf(", as TomTom's junction view (0x169 arrow and distance off, bar only in the lanes)");
        }
        printf(" -> setSignals %s%s%s\n", rc == 0 ? "ACCEPTED" : "FAILED", rc == 0 ? "" : ": ",
               rc == 0 ? "" : cluster_last_error());
        return rc == 0 ? 0 : 1;
    }
    if (!text) {
        usage(argv[0]);
        return 2;
    }

    unsigned char shown[CLUSTER_MEDIA_TEXT];
    size_t len = cluster_media_text(text, artist, shown);
    int rc = cluster_test_inject(offset, text, artist);
    char at[64] = "this firmware's numbers";
    if (offset >= 0)
        snprintf(at, sizeof at, "offset %+d (media base %d, text ID %d)", offset, 1069 + offset, 1078 + offset);
    printf("nac-clustertest: %s, text \"%.*s\" -> setSignals %s%s%s\n", at, (int)len, (const char *)shown,
           rc == 0 ? "ACCEPTED" : "FAILED", rc == 0 ? "" : ": ", rc == 0 ? "" : cluster_last_error());
    return rc == 0 ? 0 : 1;
}
