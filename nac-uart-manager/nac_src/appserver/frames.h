/* The NAC's CAN frames as they are, for the web app to decode itself (with the
 * AEE2010 table, can_table/ in nac-uart-manager) when the bridge can't be
 * reached: GET canframes.json, always answered by the NAC. Keeps the latest
 * frame of every ID and the last FRAMES_RING frames in order.
 *
 * Request data {"since": N, "run": R}: N and R from the previous reply, none
 * at first. Reply data:
 *   {"protocol":"AEE2010","run":R,"seq":S,"snapshot":B,"frames":[["0F6","3C...",age_ms],...]}
 * With B false, the frames after N, oldest first. With B true (no N, N too old,
 * or R from an earlier run of the service), the latest frame of every ID
 * instead: start over from these. age_ms: how long ago the frame came. */
#ifndef APPSERVER_FRAMES_H
#define APPSERVER_FRAMES_H

#include <stdint.h>

#define FRAMES_RING 512
#define FRAMES_IDS 128

void frames_feed(uint32_t id, const uint8_t *data, int len, uint32_t now_ms);

/* The reply to GET canframes.json, {"ok":true,"data":{...}}; malloc'd. */
char *frames_reply(unsigned long since, unsigned long run, uint32_t now_ms);

#endif
