/* Test helper: compresses stdin (at most DEFLATE_MAX_INPUT bytes) to stdout
 * with deflate_raw. test_liveview.py checks the output with Python's zlib. */

#include <stdio.h>
#include <stdlib.h>

#include "deflate.h"

int main(int argc, char **argv)
{
    static unsigned char in[DEFLATE_MAX_INPUT + 1], out[DEFLATE_MAX_INPUT + 64];
    size_t n = fread(in, 1, sizeof in, stdin);
    if (n > DEFLATE_MAX_INPUT)
        return 2;
    struct deflate_ctx *c = deflate_new(argc > 1 ? atoi(argv[1]) : 16);
    size_t m = c ? deflate_raw(c, in, n, out, sizeof out) : 0;
    if (!m)
        return 1;
    fwrite(out, 1, m, stdout);
    deflate_free(c);
    return 0;
}
