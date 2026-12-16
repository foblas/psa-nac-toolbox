/* Android Auto 1.6+ navigation messages, decoded (ANDROID_AUTO.md, "Lanes
 * arrive at 1.6"): the phone sends NavigationNotification (0x8006) and the new
 * NavigationNextTurnDistanceEvent (0x8007) instead of 0x8004/0x8005 to head
 * units that report 1.6. Plain protobuf; field numbers from the community
 * definitions (github.com/mrmees/open-android-auto, oaa/navigation/), checked
 * against bench captures. No allocation; every read is bounds-checked, since
 * this runs inside the NAC's Android Auto service. */
#ifndef AANAV_NAVPB_H
#define AANAV_NAVPB_H

#define NAVPB_ROAD_MAX 256
#define NAVPB_LANES_MAX 64   /* the lanes as text: "4*,1", see below */
#define NAVPB_TEXT_MAX 32

/* The first step of a NavigationNotification */
struct navpb_step {
    int maneuver;   /* ManeuverType (0-50), -1 when missing */
    int number;     /* roundabout exit number, 0 when missing */
    int angle;      /* roundabout turn angle, 0 when missing */
    char road[NAVPB_ROAD_MAX];   /* road_info.road_names[0], else the instruction */
    /* The lanes, left to right, separated by ','; each lane its directions
     * separated by '+', each one LaneShape (0-9) with '*' when recommended:
     * "4*,1" = a left-turn lane to take, then a straight lane. "" for none. */
    char lanes[NAVPB_LANES_MAX];
    int lane_count;
};

/* 0x8007: the next step's distance, and the first destination's */
struct navpb_distance {
    int meters;          /* to the step (0 when the phone leaves it out) */
    int seconds;         /* to the step */
    int display_e3;      /* the shown number x 1000 ("0.5" -> 500), -1 unknown */
    int unit;            /* DistanceDisplayUnit: 1 m, 2 km, 3 km (0.1), 4 mi, 5 mi (0.1), 6 ft, 7 yd */
    int dest_meters;     /* to the destination, -1 when missing */
    int dest_seconds;    /* -1 when missing */
    char eta[NAVPB_TEXT_MAX];  /* the phone's arrival time text, e.g. "3:09" */
};

/* 1 when p held at least one step (out filled), else 0 */
int navpb_notification(const unsigned char *p, int len, struct navpb_step *out);

/* 1 when p held a step distance (out filled), else 0 */
int navpb_distance(const unsigned char *p, int len, struct navpb_distance *out);

/* The NavigationStatus (0x8003) value: 0 unavailable, 1 active, 2 inactive,
 * 3 rerouting (1.6 only); -1 when p isn't one */
int navpb_status(const unsigned char *p, int len);

/* The 0x8004 NextTurn event and side (1 left, 2 right, 3 unspecified) the
 * service and nac-appserver already know, for a 1.6 ManeuverType */
void navpb_old_event(int maneuver, int *event, int *side);

#endif
