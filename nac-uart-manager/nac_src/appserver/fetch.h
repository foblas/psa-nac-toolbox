/* Downloading the web app from the bridge, the way the NAC browser does:
 * the bundle with chunks-v1 (metadata, then text messages) and the bootloader
 * from the startup socket. */
#ifndef APPSERVER_FETCH_H
#define APPSERVER_FETCH_H

#include <stddef.h>

struct fetch_result {
    int changed;          /* 1: a new copy was written */
    char id[33];          /* the bridge's bundle ID (also when unchanged) */
    size_t size;          /* the envelope's size */
    char error[200];      /* set when the download failed */
};

/*
 * Fetches from ws://host:port/ into the www folder, unless the bridge's
 * bundle ID equals current_id. The envelope is checked against the transfer
 * metadata (size, bundle ID = first 32 hex digits of its SHA-256); both files
 * are written under temporary names and renamed only when complete, the
 * bundle last. Returns 0 on success (changed or not), -1 on an error.
 */
int fetch_app(const char *host, int port, const char *www, const char *current_id, struct fetch_result *r);

#endif
