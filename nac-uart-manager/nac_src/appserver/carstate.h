/* The car state the NAC can see itself (step 4 of the NAC app service): the
 * CAN frames the VUC passes on, decoded by the bridge's own AEE2010 handlers
 * (Parse(), from the bridge repo, see nac_src/bridge/), into the bridge's
 * CarState and its carstate.json field set. C interface; carstate.cpp. */
#ifndef APPSERVER_CARSTATE_H
#define APPSERVER_CARSTATE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Works out which fields each CAN ID writes. Call once before the rest. */
void carstate_init(void);

/* A CAN frame from vuc_can (via vuc_spy). now_ms: a monotonic clock. */
void carstate_feed(uint32_t id, const uint8_t *data, int len, uint32_t now_ms);

/* The bridge's reply to GET carstate.json ({"ok":true,"data":{...}}), seen in
 * the relay: its values seed the fields the NAC hasn't received (yet). */
void carstate_seed(const char *reply, size_t len);

/* The reply to GET carstate.json from what is known: {"ok":true,"data":{...}}
 * with only the fields that have a value (from CAN or a bridge reply), or
 * {"ok":false,"error":"bridge-offline"} when nothing is known. malloc'd. */
char *carstate_reply(uint32_t now_ms);

/* Fields with a value now; frames fed so far. */
int carstate_known(uint32_t now_ms);
unsigned long carstate_frames(void);

#ifdef __cplusplus
}
#endif
#endif
