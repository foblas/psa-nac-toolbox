/* SHA-1 (for the WebSocket handshake), SHA-256 (for the app bundle's ID) and
 * base64, small and self-contained. */
#ifndef APPSERVER_HASH_H
#define APPSERVER_HASH_H

#include <stddef.h>
#include <stdint.h>

void sha1(const void *data, size_t len, uint8_t out[20]);
void sha256(const void *data, size_t len, uint8_t out[32]);

/* Writes the base64 text of data (with '=' padding) and a terminating NUL;
 * out needs 4 * ((len + 2) / 3) + 1 bytes. */
void base64(const void *data, size_t len, char *out);

/* Lowercase hex of the first n bytes; out needs 2 * n + 1 bytes. */
void hex(const uint8_t *data, size_t n, char *out);

#endif
