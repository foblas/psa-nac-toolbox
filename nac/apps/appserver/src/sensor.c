/* A connection to SensorFramework: see sensor.h */
#define _GNU_SOURCE
#include "sensor.h"

#include <stdio.h>
#include <unistd.h>

int sensor_connect(const char *member, struct dbus_bus *peer, char *queue, size_t queue_size, char *why,
                   size_t why_size)
{
    struct dbus_bus bus;
    struct dbus_message reply;
    char address[128], reason[256];
    if (dbus_open(&bus) < 0) {
        snprintf(why, why_size, "can't connect to the system bus");
        return -1;
    }
    int rc = dbus_call_why(&bus, "com.contiautomotive.sensor", "/com/contiautomotive/sensor",
                           "com.contiautomotive.sensor.ISensorConnection", member, NULL, NULL, &reply, reason,
                           sizeof reason);
    dbus_close(&bus);
    if (rc < 0) {
        snprintf(why, why_size, "%s: %s", member, reason);
        return -1;
    }
    if (queue)
        dbus_align(&reply.body, 8);     /* a struct of both */
    const char *text = dbus_string(&reply.body);
    snprintf(address, sizeof address, "%s", text && !reply.body.bad ? text : "");
    if (queue) {
        text = dbus_string(&reply.body);
        snprintf(queue, queue_size, "%s", text && !reply.body.bad ? text : "");
    }
    dbus_free(&reply);
    for (int i = 0; address[0] && i < 6; i++) {
        if (i)
            usleep(200 * 1000);
        if (dbus_open_peer(peer, address) == 0)
            return 0;
    }
    snprintf(why, why_size, "can't connect to SensorFramework at \"%s\"", address);
    return -1;
}
