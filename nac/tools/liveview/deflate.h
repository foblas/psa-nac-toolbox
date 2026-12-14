/*
 * A small raw-deflate (RFC 1951) encoder: LZ77 with hash chains, then one
 * block with dynamic Huffman codes, fixed codes or no compression, whichever
 * is smallest. Output is read by Python's zlib.decompress(data, -15).
 *
 * The NAC has no zlib that a static program can link, and BusyBox gzip is
 * slow (about 1.6 MB/s), so nac-liveview brings its own.
 */
#ifndef NAC_DEFLATE_H
#define NAC_DEFLATE_H

#include <stddef.h>

#define DEFLATE_MAX_INPUT 32768 /* one block, all of it inside the 32 KiB window */

struct deflate_ctx;

/* chain: how many earlier positions to try per match (more = smaller, slower) */
struct deflate_ctx *deflate_new(int chain);
void deflate_free(struct deflate_ctx *c);

/* Compresses in[0..n) (n <= DEFLATE_MAX_INPUT) into out as one final block.
 * cap >= n + 16 is always enough. Returns the length, or 0 on error. */
size_t deflate_raw(struct deflate_ctx *c, const unsigned char *in, size_t n,
                   unsigned char *out, size_t cap);

#endif
