/* Raw-deflate encoder, see deflate.h. */

#include "deflate.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define HASH_BITS 14
#define HASH_SIZE (1u << HASH_BITS)
#define MIN_MATCH 3
#define MAX_MATCH 258
#define NICE_MATCH 128 /* stop searching at a match this long */
#define LITLEN_N 286
#define DIST_N 30
#define CL_N 19
#define MAX_BITS 15
#define MAX_CL_BITS 7

static const uint16_t len_base[29] = {3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
                                      35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
static const uint8_t len_extra[29] = {0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
                                      3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
static const uint16_t dist_base[30] = {1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129,
                                       193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097,
                                       6145, 8193, 12289, 16385, 24577};
static const uint8_t dist_extra[30] = {0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6,
                                       6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};
/* order the code-length code lengths are sent in */
static const uint8_t cl_order[CL_N] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};

/* One LZ77 token: a literal (dist == 0, value = byte) or a match (value = length). */
struct token {
    uint16_t value;
    uint16_t dist;
};

struct deflate_ctx {
    int chain;
    int32_t head[HASH_SIZE];
    int32_t prev[DEFLATE_MAX_INPUT];
    struct token tok[DEFLATE_MAX_INPUT];
};

struct deflate_ctx *deflate_new(int chain)
{
    struct deflate_ctx *c = malloc(sizeof *c);
    if (c)
        c->chain = chain < 1 ? 1 : chain;
    return c;
}

void deflate_free(struct deflate_ctx *c)
{
    free(c);
}

static int len_code(unsigned len) /* 3..258 -> 0..28 (symbol - 257) */
{
    int lo = 0, hi = 28;
    while (lo < hi) {
        int mid = (lo + hi + 1) / 2;
        if (len_base[mid] <= len)
            lo = mid;
        else
            hi = mid - 1;
    }
    return lo;
}

static int dist_code(unsigned dist) /* 1..32768 -> 0..29 */
{
    int lo = 0, hi = 29;
    while (lo < hi) {
        int mid = (lo + hi + 1) / 2;
        if (dist_base[mid] <= dist)
            lo = mid;
        else
            hi = mid - 1;
    }
    return lo;
}

static inline uint32_t hash3(const unsigned char *p)
{
    uint32_t x = p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16;
    return (x * 2654435761u) >> (32 - HASH_BITS);
}

/* LZ77 with hash chains, greedy. Returns the number of tokens. */
static size_t lz77(struct deflate_ctx *c, const unsigned char *in, size_t n)
{
    size_t ntok = 0, i = 0;
    for (size_t h = 0; h < HASH_SIZE; h++)
        c->head[h] = -1;
    while (i < n) {
        unsigned best = 0, best_dist = 0;
        if (i + MIN_MATCH <= n) {
            uint32_t h = hash3(in + i);
            int32_t j = c->head[h];
            unsigned max = n - i < MAX_MATCH ? (unsigned)(n - i) : MAX_MATCH;
            int chain = c->chain;
            while (j >= 0 && chain-- > 0) {
                const unsigned char *p = in + i, *q = in + j;
                if (q[best < max ? best : 0] == p[best < max ? best : 0] && q[0] == p[0]) {
                    unsigned l = 0;
                    while (l < max && p[l] == q[l])
                        l++;
                    if (l > best) {
                        best = l;
                        best_dist = (unsigned)(i - (size_t)j);
                        if (l >= NICE_MATCH || l == max)
                            break;
                    }
                }
                j = c->prev[j];
            }
            c->prev[i] = c->head[h];
            c->head[h] = (int32_t)i;
        }
        if (best >= MIN_MATCH) {
            c->tok[ntok].value = (uint16_t)best;
            c->tok[ntok].dist = (uint16_t)best_dist;
            ntok++;
            /* index the positions inside the match (all of a short one,
             * the start and end of a long run, which is enough to find it again) */
            size_t end = i + best;
            for (size_t k = i + 1; k < end; k++) {
                if (best > 32 && k > i + 8 && k + 8 < end)
                    continue;
                if (k + MIN_MATCH <= n) {
                    uint32_t h = hash3(in + k);
                    c->prev[k] = c->head[h];
                    c->head[h] = (int32_t)k;
                }
            }
            i = end;
        } else {
            c->tok[ntok].value = in[i];
            c->tok[ntok].dist = 0;
            ntok++;
            i++;
        }
    }
    return ntok;
}

/* Huffman code lengths for freq[0..n), at most maxbits long. Symbols with
 * freq 0 get length 0. At least two symbols must have freq > 0. */
static void huffman_lengths(const uint32_t *freq, int n, int maxbits, uint8_t *len)
{
    int sym[LITLEN_N], m = 0;
    uint32_t weight[2 * LITLEN_N];
    int parent[2 * LITLEN_N], depth[2 * LITLEN_N], count[2 * LITLEN_N + 1];

    memset(len, 0, (size_t)n);
    for (int s = 0; s < n; s++)
        if (freq[s])
            sym[m++] = s;
    if (m == 0)
        return;
    if (m == 1) {
        len[sym[0]] = 1;
        return;
    }
    /* sort by frequency, ascending (insertion sort: n <= 286) */
    for (int a = 1; a < m; a++) {
        int s = sym[a], b = a - 1;
        while (b >= 0 && freq[sym[b]] > freq[s]) {
            sym[b + 1] = sym[b];
            b--;
        }
        sym[b + 1] = s;
    }
    /* two-queue Huffman: leaves 0..m-1 (sorted), internal nodes m.. in order */
    for (int a = 0; a < m; a++)
        weight[a] = freq[sym[a]];
    int leaf = 0, inner = m;
    for (int next = m; next < 2 * m - 1; next++) {
        int pick[2];
        for (int k = 0; k < 2; k++) {
            if (leaf < m && (inner >= next || weight[leaf] <= weight[inner]))
                pick[k] = leaf++;
            else
                pick[k] = inner++;
        }
        weight[next] = weight[pick[0]] + weight[pick[1]];
        parent[pick[0]] = parent[pick[1]] = next;
    }
    depth[2 * m - 2] = 0;
    for (int k = 2 * m - 3; k >= 0; k--)
        depth[k] = depth[parent[k]] + 1;
    /* count leaves per depth, then limit to maxbits (keeps the code complete:
     * a pair of deepest leaves becomes one leaf a level up, and a shallower
     * leaf splits into two to make up for it) */
    int maxdepth = 0;
    memset(count, 0, sizeof count);
    for (int a = 0; a < m; a++) {
        count[depth[a]]++;
        if (depth[a] > maxdepth)
            maxdepth = depth[a];
    }
    for (int d = maxdepth; d > maxbits; d--) {
        while (count[d] > 0) {
            int j = d - 2;
            while (j > 0 && count[j] == 0)
                j--;
            count[d] -= 2;
            count[d - 1] += 1;
            count[j + 1] += 2;
            count[j] -= 1;
        }
    }
    /* the least frequent symbols get the longest codes */
    int a = 0;
    for (int d = maxbits < maxdepth ? maxbits : maxdepth; d >= 1; d--)
        for (int k = 0; k < count[d]; k++)
            len[sym[a++]] = (uint8_t)d;
}

/* Canonical codes (RFC 1951 3.2.2), bit-reversed for LSB-first output. */
static void make_codes(const uint8_t *len, int n, uint16_t *code)
{
    uint16_t bl_count[MAX_BITS + 1] = {0}, next[MAX_BITS + 2];
    for (int s = 0; s < n; s++)
        bl_count[len[s]]++;
    bl_count[0] = 0;
    uint16_t c = 0;
    for (int b = 1; b <= MAX_BITS; b++) {
        c = (uint16_t)((c + bl_count[b - 1]) << 1);
        next[b] = c;
    }
    for (int s = 0; s < n; s++) {
        int l = len[s];
        if (!l) {
            code[s] = 0;
            continue;
        }
        uint16_t v = next[l]++, r = 0;
        for (int b = 0; b < l; b++)
            r = (uint16_t)(r << 1 | ((v >> b) & 1));
        code[s] = r;
    }
}

struct bits {
    unsigned char *out;
    size_t pos, cap;
    uint32_t buf;
    int cnt;
    int overflow;
};

static inline void put(struct bits *b, uint32_t value, int n)
{
    b->buf |= value << b->cnt;
    b->cnt += n;
    while (b->cnt >= 8) {
        if (b->pos < b->cap)
            b->out[b->pos++] = (unsigned char)b->buf;
        else
            b->overflow = 1;
        b->buf >>= 8;
        b->cnt -= 8;
    }
}

static void flush_bits(struct bits *b)
{
    if (b->cnt > 0)
        put(b, 0, 8 - b->cnt);
}

/* The code-length sequence of a dynamic block, run-length coded:
 * sym[k] in 0..18, extra[k] its extra-bit value. Returns the count. */
static int cl_symbols(const uint8_t *lens, int total, uint8_t *sym, uint8_t *extra)
{
    int k = 0, i = 0;
    while (i < total) {
        int l = lens[i], run = 1;
        while (i + run < total && lens[i + run] == l)
            run++;
        i += run;
        if (l == 0) {
            while (run >= 11) {
                int r = run < 138 ? run : 138;
                sym[k] = 18, extra[k++] = (uint8_t)(r - 11);
                run -= r;
            }
            if (run >= 3) {
                sym[k] = 17, extra[k++] = (uint8_t)(run - 3);
                run = 0;
            }
            while (run-- > 0)
                sym[k] = 0, extra[k++] = 0;
        } else {
            sym[k] = (uint8_t)l, extra[k++] = 0;
            run--;
            while (run >= 3) {
                int r = run < 6 ? run : 6;
                sym[k] = 16, extra[k++] = (uint8_t)(r - 3);
                run -= r;
            }
            while (run-- > 0)
                sym[k] = (uint8_t)l, extra[k++] = 0;
        }
    }
    return k;
}

static const uint8_t cl_extra_bits[CL_N] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 3, 7};

static void put_tokens(struct bits *b, const struct token *tok, size_t ntok,
                       const uint8_t *ll_len, const uint16_t *ll_code,
                       const uint8_t *d_len, const uint16_t *d_code)
{
    for (size_t t = 0; t < ntok; t++) {
        if (!tok[t].dist) {
            put(b, ll_code[tok[t].value], ll_len[tok[t].value]);
            continue;
        }
        int lc = len_code(tok[t].value), dc = dist_code(tok[t].dist);
        put(b, ll_code[257 + lc], ll_len[257 + lc]);
        if (len_extra[lc])
            put(b, tok[t].value - len_base[lc], len_extra[lc]);
        put(b, d_code[dc], d_len[dc]);
        if (dist_extra[dc])
            put(b, tok[t].dist - dist_base[dc], dist_extra[dc]);
    }
    put(b, ll_code[256], ll_len[256]);
}

size_t deflate_raw(struct deflate_ctx *c, const unsigned char *in, size_t n,
                   unsigned char *out, size_t cap)
{
    if (n > DEFLATE_MAX_INPUT)
        return 0;
    size_t ntok = lz77(c, in, n);

    uint32_t ll_freq[LITLEN_N] = {0}, d_freq[DIST_N] = {0};
    uint64_t extra_bits = 0; /* the same for both Huffman block types */
    for (size_t t = 0; t < ntok; t++) {
        if (!c->tok[t].dist) {
            ll_freq[c->tok[t].value]++;
        } else {
            int lc = len_code(c->tok[t].value), dc = dist_code(c->tok[t].dist);
            ll_freq[257 + lc]++;
            d_freq[dc]++;
            extra_bits += len_extra[lc] + dist_extra[dc];
        }
    }
    ll_freq[256] = 1;

    /* fixed codes (RFC 1951 3.2.6) */
    uint8_t fl_len[LITLEN_N + 2], fd_len[DIST_N];
    uint16_t fl_code[LITLEN_N + 2], fd_code[DIST_N];
    for (int s = 0; s < LITLEN_N + 2; s++)
        fl_len[s] = s < 144 ? 8 : s < 256 ? 9 : s < 280 ? 7 : 8;
    for (int s = 0; s < DIST_N; s++)
        fd_len[s] = 5;
    uint64_t fixed_cost = 3 + extra_bits;
    for (int s = 0; s < LITLEN_N; s++)
        fixed_cost += (uint64_t)ll_freq[s] * fl_len[s];
    for (int s = 0; s < DIST_N; s++)
        fixed_cost += (uint64_t)d_freq[s] * 5;

    /* dynamic codes: every tree needs at least two used symbols to be complete */
    uint32_t llf[LITLEN_N], df[DIST_N];
    memcpy(llf, ll_freq, sizeof llf);
    memcpy(df, d_freq, sizeof df);
    int used = 0;
    for (int s = 0; s < LITLEN_N; s++)
        used += llf[s] != 0;
    if (used < 2)
        llf[llf[0] ? 1 : 0] = 1;
    used = 0;
    for (int s = 0; s < DIST_N; s++)
        used += df[s] != 0;
    for (int s = 0; used < 2 && s < DIST_N; s++)
        if (!df[s])
            df[s] = 1, used++;
    uint8_t ll_len[LITLEN_N], d_len[DIST_N];
    huffman_lengths(llf, LITLEN_N, MAX_BITS, ll_len);
    huffman_lengths(df, DIST_N, MAX_BITS, d_len);
    int hlit = LITLEN_N, hdist = DIST_N;
    while (hlit > 257 && !ll_len[hlit - 1])
        hlit--;
    while (hdist > 1 && !d_len[hdist - 1])
        hdist--;
    uint8_t lens[LITLEN_N + DIST_N], cl_sym[LITLEN_N + DIST_N], cl_ext[LITLEN_N + DIST_N];
    memcpy(lens, ll_len, (size_t)hlit);
    memcpy(lens + hlit, d_len, (size_t)hdist);
    int ncl = cl_symbols(lens, hlit + hdist, cl_sym, cl_ext);
    uint32_t cl_freq[CL_N] = {0};
    for (int k = 0; k < ncl; k++)
        cl_freq[cl_sym[k]]++;
    used = 0;
    for (int s = 0; s < CL_N; s++)
        used += cl_freq[s] != 0;
    uint32_t clf[CL_N];
    memcpy(clf, cl_freq, sizeof clf);
    for (int s = 0; used < 2 && s < CL_N; s++)
        if (!clf[s])
            clf[s] = 1, used++;
    uint8_t cl_len[CL_N];
    huffman_lengths(clf, CL_N, MAX_CL_BITS, cl_len);
    int hclen = CL_N;
    while (hclen > 4 && !cl_len[cl_order[hclen - 1]])
        hclen--;
    uint64_t dyn_cost = 3 + 5 + 5 + 4 + 3 * (uint64_t)hclen + extra_bits;
    for (int k = 0; k < ncl; k++)
        dyn_cost += cl_len[cl_sym[k]] + cl_extra_bits[cl_sym[k]];
    for (int s = 0; s < LITLEN_N; s++)
        dyn_cost += (uint64_t)ll_freq[s] * ll_len[s];
    for (int s = 0; s < DIST_N; s++)
        dyn_cost += (uint64_t)d_freq[s] * d_len[s];

    uint64_t stored_cost = (n + 5) * 8 + 7;
    struct bits b = {out, 0, cap, 0, 0, 0};

    if (stored_cost <= fixed_cost && stored_cost <= dyn_cost) {
        put(&b, 1, 1); /* final */
        put(&b, 0, 2); /* stored */
        flush_bits(&b);
        put(&b, (uint32_t)n & 0xffff, 16);
        put(&b, ~(uint32_t)n & 0xffff, 16);
        if (b.pos + n > cap)
            return 0;
        memcpy(out + b.pos, in, n);
        return b.pos + n;
    }
    if (fixed_cost <= dyn_cost) {
        make_codes(fl_len, LITLEN_N + 2, fl_code);
        make_codes(fd_len, DIST_N, fd_code);
        put(&b, 1, 1);
        put(&b, 1, 2); /* fixed Huffman */
        put_tokens(&b, c->tok, ntok, fl_len, fl_code, fd_len, fd_code);
    } else {
        uint16_t ll_code[LITLEN_N], d_code[DIST_N], cl_code[CL_N];
        make_codes(ll_len, LITLEN_N, ll_code);
        make_codes(d_len, DIST_N, d_code);
        make_codes(cl_len, CL_N, cl_code);
        put(&b, 1, 1);
        put(&b, 2, 2); /* dynamic Huffman */
        put(&b, (uint32_t)(hlit - 257), 5);
        put(&b, (uint32_t)(hdist - 1), 5);
        put(&b, (uint32_t)(hclen - 4), 4);
        for (int k = 0; k < hclen; k++)
            put(&b, cl_len[cl_order[k]], 3);
        for (int k = 0; k < ncl; k++) {
            put(&b, cl_code[cl_sym[k]], cl_len[cl_sym[k]]);
            if (cl_extra_bits[cl_sym[k]])
                put(&b, cl_ext[k], cl_extra_bits[cl_sym[k]]);
        }
        put_tokens(&b, c->tok, ntok, ll_len, ll_code, d_len, d_code);
    }
    flush_bits(&b);
    return b.overflow ? 0 : b.pos;
}
