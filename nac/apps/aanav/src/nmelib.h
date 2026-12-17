/* Where the lanes patch (aanav.c) finds its places in Cinemo's
 * libNmeAndroidAuto.so, which has no names for them.
 *
 * A build of the library with other addresses needs one line in the table in
 * nmelib.c: tools/firmware_tables.py prints it from the firmware's files. The
 * line is chosen by the code found at its addresses, not by the firmware's
 * version, so one line serves every firmware with that code. */
#ifndef AANAV_NMELIB_H
#define AANAV_NMELIB_H

struct nmelib {
    unsigned version1, version2;  /* "mov r2, #5": the minor version in the two version requests */
    unsigned dispatch;            /* the navigation endpoint's message handler */
    unsigned slot;                /* its entry in the endpoint's function table */
    unsigned unexpected;          /* MessageRouter::sendUnexpectedMessage(self, channel) */
    unsigned route;               /* MessageRouter::routeMessage(self, channel, msg) */
};

#define NMELIB_VERSION_INSN 0xe3a02005U  /* mov r2, #5 */

/* The table's line for the library loaded at base, NULL when there is none.
 * Every word the patches rely on is checked, and only read. */
const struct nmelib *nmelib_find(const unsigned char *base);

#endif
