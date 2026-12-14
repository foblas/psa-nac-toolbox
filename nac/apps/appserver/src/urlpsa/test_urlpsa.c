/* Host test of the URL_PSA parser (nac-urlpsa itself needs the NAC). */
#include <stdio.h>
#include <string.h>

#include "parse.h"

static int failures;

static void pad_and_parse(const char *url, struct urlpsa *u)
{
    unsigned char raw[100];
    memset(raw, ' ', sizeof raw);
    size_t n = strlen(url);
    memcpy(raw, url, n < sizeof raw ? n : sizeof raw);
    urlpsa_parse(raw, sizeof raw, u);
}

static void expect(const char *url, enum urlpsa_kind kind, unsigned ip, unsigned port)
{
    struct urlpsa u;
    pad_and_parse(url, &u);
    if (u.kind != kind || u.ip != ip || u.port != port) {
        printf("FAIL: %s\n  got %s %08x:%u, expected %s %08x:%u\n", url, urlpsa_kind_name(u.kind), u.ip, u.port,
               urlpsa_kind_name(kind), ip, port);
        failures++;
    }
}

int main(void)
{
    expect("file:///usr/share/brw/local/index.html", URLPSA_FACTORY, 0, 0);
    expect("data:text/html,<body onload=H='0xc0a8640f';eval(System.Settings.Value('L'))>",
           URLPSA_LOADER, 0xc0a8640f, 0);
    expect("data:text/html,<body onload=H='0xC0A86401';eval(System.Settings.Value('L'))>",
           URLPSA_LOADER, 0xc0a86401, 0);
    expect("data:text/html,<body onload=H='0xc0a86403:80/a/';eval(System.Settings.Value('L'))>",
           URLPSA_LOADER, 0xc0a86403, 80);
    expect("data:text/html,<body onclick=new(WebSocket)('ws://0xc0a86401').onmessage=function(e){eval(e.data)}>",
           URLPSA_BRIDGE, 0xc0a86401, 0);
    /* not ours, or broken */
    expect("http://www.example.com/", URLPSA_OTHER, 0, 0);
    expect("file:///usr/share/brw/local/index.htmlx", URLPSA_OTHER, 0, 0);
    expect("data:text/html,<body onload=H='0xc0a8640';eval(System.Settings.Value('L'))>", URLPSA_OTHER, 0, 0);
    expect("data:text/html,<body onload=H='0xc0a8640f0';eval(System.Settings.Value('L'))>", URLPSA_OTHER, 0, 0);
    expect("data:text/html,<body onload=H='0xc0a8640f:0';eval(System.Settings.Value('L'))>", URLPSA_OTHER, 0, 0);
    expect("data:text/html,<body onload=H='0xc0a8640f';alert(1)>", URLPSA_OTHER, 0, 0);
    expect("", URLPSA_OTHER, 0, 0);

    /* trailing spaces and NULs are trimmed, unprintable bytes shown as '?' */
    struct urlpsa u;
    unsigned char raw[100];
    memset(raw, 0, sizeof raw);
    memcpy(raw, "abc\x01  ", 6);
    urlpsa_parse(raw, sizeof raw, &u);
    if (strcmp(u.url, "abc?") != 0) {
        printf("FAIL: trimmed url '%s'\n", u.url);
        failures++;
    }
    pad_and_parse("file:///usr/share/brw/local/index.html", &u);
    if (strcmp(u.url, "file:///usr/share/brw/local/index.html") != 0) {
        printf("FAIL: url '%s'\n", u.url);
        failures++;
    }
    if (failures) {
        printf("%d urlpsa test(s) failed\n", failures);
        return 1;
    }
    printf("urlpsa tests passed\n");
    return 0;
}
