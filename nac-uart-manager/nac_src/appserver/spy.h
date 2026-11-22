/* /dev/vuc_spy (step 4 of the NAC app service). The driver hands each copy of
 * the NAC <-> VUC link traffic to only one of its readers, so a second reader
 * (nac-vucspy, the PC's VUC tab) would take frames away from the car state and
 * see only part of the traffic itself. So nac-appserver is the one reader: it
 * decodes the CAN frames in it (carstate_feed) and passes every copy on to the
 * clients of a local socket (AF_UNIX, SOCK_SEQPACKET: one packet per copy),
 * which nac-vucspy reads instead of the device while the service runs. */
#ifndef APPSERVER_SPY_H
#define APPSERVER_SPY_H

#include <stddef.h>
#include <stdint.h>

#define SPY_SOCKET "/tmp/nac-appserver.spy"

/* Starts the reader (and the socket, unless socket_path is NULL or ""). The
 * device is retried every few seconds while it can't be opened. A device that
 * isn't a character device (tests) is read as a stream of copies, each with a
 * 2-byte little-endian length in front. */
void spy_start(const char *device, const char *socket_path);

/* The CAN frame in one spy copy (an 8-byte header, then the link frame
 * aa aa <seq> <len> <channel> <message> <checksum>); 1 when it is one. */
int spy_can_frame(const uint8_t *copy, size_t len, uint32_t *id, const uint8_t **data, int *dlc);

unsigned long spy_copies(void);

#endif
