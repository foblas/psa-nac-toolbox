/* A connection to SensorFramework, the NAC's service between the apps and the
 * CAN bus (docs/development/SPEED_LIMIT_PLAN.md, "On the NAC"). */
#ifndef APPSERVER_SENSOR_H
#define APPSERVER_SENSOR_H

#include <stddef.h>

#include "../../../common/wire.h"

/* Asks ISensorConnection.<member> for an address and connects *peer to it:
 * "getSockAddress", or "getGNSSSockAddress", which also names a message queue
 * (into queue; NULL for the other). 0, or -1 with the reason in why. An address
 * nobody connects to stays in SensorFramework, and one just handed out may not
 * answer yet, so this tries the same one for a second before it gives up. */
int sensor_connect(const char *member, struct dbus_bus *peer, char *queue, size_t queue_size, char *why,
                   size_t why_size);

#endif
