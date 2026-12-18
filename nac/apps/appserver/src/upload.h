/* Update files sent from the NAC page on a phone (nac-appserver's -W port), for
 * the USB updater to install as from a stick.
 *
 * POST /update/<name>, the file as the body (Content-Length), from a page of the
 * same address (Origin). <name> as on a stick:
 *   nac-update-<app>-<version>.tar.gz, nac-release-<version>.tar.gz,
 *   nac-speedmap-<region>-<yyyymmdd>.dat
 * The file goes into the updater's inbox, CUSTOM/.update-inbox/job-phone-<n>/,
 * where the PC manager puts its packages too; the updater
 * (nac/apps/usbupdate/start.d/40-usbupdate.sh) looks there every 5 s, checks
 * it and installs it. As with the manager, it doesn't refuse an older release:
 * the page asks first. Reply: {"ok":true,"job":"job-phone-<n>"}.
 *
 * GET /update/<job>: {"ok":true,"state":"waiting"|"installing"|"done"|"gone",
 *   "result":"<the updater's result, lines>"}. A job stays until the next upload.
 *
 * Errors: {"ok":false,"error":"<text>"}. One upload at a time. */
#ifndef APPSERVER_UPLOAD_H
#define APPSERVER_UPLOAD_H

#include <stddef.h>

#define UPLOAD_MAX (64ULL * 1024 * 1024)

/* 1 when name is one of the file names above */
int upload_name_ok(const char *name);

/* Receives len bytes from fd into the inbox: the first have bytes are in start
 * (read with the request head). Returns the reply (malloc'd, NULL: no memory)
 * and its HTTP status in *status. */
char *upload_receive(int fd, const char *name, unsigned long long len, const char *start, size_t have,
                     const char **status);

/* The reply to GET /update/<job> */
char *upload_status(const char *job, const char **status);

#endif
