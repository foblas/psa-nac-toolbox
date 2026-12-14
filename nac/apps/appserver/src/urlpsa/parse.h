/* What the NAC's start page (URL_PSA) points at: the factory page, the
 * bridge's Direct page or loader bootstrap, or something else. Freestanding
 * (no libc), so nac-urlpsa can link without the build machine's libc. */
#ifndef URLPSA_PARSE_H
#define URLPSA_PARSE_H

enum urlpsa_kind { URLPSA_FACTORY, URLPSA_BRIDGE, URLPSA_LOADER, URLPSA_OTHER };

struct urlpsa {
    enum urlpsa_kind kind;
    char url[104];      /* the value without its trailing spaces/NULs */
    unsigned ip;        /* host order; 0 when there is none */
    unsigned port;      /* 0 when the URL names none */
};

/* Parses the raw 100-byte value (ASCII, padded with spaces). */
void urlpsa_parse(const unsigned char *raw, int len, struct urlpsa *out);

const char *urlpsa_kind_name(enum urlpsa_kind kind);

#endif
