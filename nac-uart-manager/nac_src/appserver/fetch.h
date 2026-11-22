/* The bridge side: a small WebSocket client (also used by the relay in
 * appserver.c), and downloading the web app the way the NAC browser does: the
 * bundle with chunks-v1 (metadata, then text messages) and the bootloader
 * from the startup socket. */
#ifndef APPSERVER_FETCH_H
#define APPSERVER_FETCH_H

#include <stddef.h>

/* A WebSocket client connection: the socket and what was read ahead. */
struct wsc {
    int fd;
    char buf[8192];
    size_t have, used;
};

/* Connects to ws://host:port<path> (host: an IPv4 address) with Origin: null.
 * connect_ms limits the TCP connect; reads and writes time out after 15 s.
 * Returns 0, or -1 with the reason in err. */
int wsc_connect(struct wsc *c, const char *host, int port, const char *path, int connect_ms,
                char *err, size_t errcap);

/* Exactly len bytes (the read-ahead first); 0 or -1. */
int wsc_read_exact(struct wsc *c, void *out, size_t len);

/* Sends one frame, masked as a client must. b0 is the first header byte
 * (FIN and opcode). 0 or -1. */
int wsc_send(int fd, int b0, const void *data, size_t len);

/* Sends a normal close (1000) and closes the socket. */
void wsc_close(struct wsc *c);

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
