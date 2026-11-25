#define _GNU_SOURCE
#include "elm327_psa.h"
#include "elm327.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define REPLY_TIMEOUT_MS 3000
#define SETUP_TIMEOUT_MS 4000
#define MAX_ISOTP_BYTES 4095
/* The adapter's text for the longest reply: an index and a newline per seven bytes. */
#define ANSWER_CAP 16384

static const char hex_digits[] = "0123456789ABCDEF";
static const char error_reply[] = {0x7F, 0x00, 0x00, '\r', '\n'};

static long long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int hex_digit(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

static long hex_value(const char *text, size_t count)
{
    long value = 0;
    for (size_t i = 0; i < count; i++) {
        int d = hex_digit(text[i]);
        if (d < 0)
            return -1;
        value = value * 16 + d;
    }
    return value;
}

/* Digit by digit: a value would overflow a 32-bit long on the NAC from "80000000" on. */
static int all_hex(const char *text, size_t count)
{
    for (size_t i = 0; i < count; i++) {
        if (hex_digit(text[i]) < 0)
            return 0;
    }
    return 1;
}

/* Uppercase, without spaces. */
static size_t normalize(char *line)
{
    char *out = line;
    for (const char *p = line; *p; p++) {
        if (*p >= 'a' && *p <= 'z')
            *out++ = (char)(*p - 'a' + 'A');
        else if (*p != ' ' && *p != '\t' && *p != '\r')
            *out++ = *p;
    }
    *out = '\0';
    return (size_t)(out - line);
}

static int16_t transform(uint8_t data_msb, uint8_t data_lsb, const uint8_t sec[3])
{
    int16_t data = (int16_t)((data_msb << 8) | data_lsb);
    int32_t result = ((data % sec[0]) * sec[2]) - ((data / sec[0]) * sec[1]);
    if (result < 0)
        result += (sec[0] * sec[2]) + sec[1];
    return (int16_t)result;
}

uint32_t elm327_psa_key(uint16_t pin, uint32_t seed)
{
    static const uint8_t sec_1[3] = {0xB2, 0x3F, 0xAA};
    static const uint8_t sec_2[3] = {0xB1, 0x02, 0xAB};
    long msb = transform(pin >> 8, pin & 0xFF, sec_1) |
               transform((seed >> 24) & 0xFF, seed & 0xFF, sec_2);
    long lsb = transform((seed >> 16) & 0xFF, (seed >> 8) & 0xFF, sec_1) |
               transform((msb >> 8) & 0xFF, msb & 0xFF, sec_2);
    /* As the bridge computes it: a negative low half is sign-extended into the high half. */
    return ((uint32_t)msb << 16) | (uint32_t)lsb;
}

static int append(char *out, size_t capacity, size_t *used, const char *data, size_t count)
{
    if (*used + count + 2 > capacity)
        return -1;
    memcpy(out + *used, data, count);
    *used += count;
    out[(*used)++] = '\n';
    out[*used] = '\0';
    return 0;
}

static const char *adapter_error(const char *line)
{
    static const char *const known[] = {"CANERROR", "BUSERROR", "BUFFERFULL", "STOPPED", "?",
                                        "DATAERROR", "FBERROR", "LVRESET", "<RXERROR", "ACTALERT"};
    for (size_t i = 0; i < sizeof known / sizeof known[0]; i++) {
        if (strcmp(line, known[i]) == 0)
            return line;
    }
    return NULL;
}

int elm327_psa_messages(char *text, char *out, size_t capacity)
{
    size_t used = 0, expected = 0, have = 0;
    char message[2 * MAX_ISOTP_BYTES + 1];
    unsigned index = 0;
    char *next;
    out[0] = '\0';
    for (char *line = strtok_r(text, "\n", &next); line; line = strtok_r(NULL, "\n", &next)) {
        size_t length = normalize(line);
        if (!length || strcmp(line, "SEARCHING...") == 0 || strcmp(line, "NODATA") == 0 ||
            strcmp(line, "OK") == 0)
            continue;
        if (adapter_error(line)) {
            snprintf(out, capacity, "ELM327 %s", line);
            return -1;
        }
        if (expected) {
            /* "n:" then up to seven bytes (six in the first block, which follows the length). */
            if (length < 3 || line[1] != ':' || hex_digit(line[0]) != (int)index || !all_hex(line + 2, length - 2) ||
                (length - 2) % 2) {
                snprintf(out, capacity, "ELM327 broken multi-frame reply");
                return -1;
            }
            size_t count = length - 2;
            if (count > expected - have)
                count = expected - have;
            memcpy(message + have, line + 2, count);
            have += count;
            index = (index + 1) % 16;
            if (have == expected) {
                if (append(out, capacity, &used, message, have) < 0)
                    return -1;
                expected = have = 0;
            }
            continue;
        }
        if (length == 3 && all_hex(line, 3)) {
            long bytes = hex_value(line, 3);
            if (bytes > 7 && bytes <= MAX_ISOTP_BYTES) {
                expected = (size_t)bytes * 2;
                have = 0;
                index = 0;
                continue;
            }
        }
        if (length % 2 || !all_hex(line, length)) {
            snprintf(out, capacity, "ELM327 %.60s", line);
            return -1;
        }
        if (append(out, capacity, &used, line, length) < 0)
            return -1;
    }
    if (expected) {
        snprintf(out, capacity, "ELM327 incomplete multi-frame reply");
        return -1;
    }
    return 0;
}

int elm327_psa_raw_messages(char *text, char *out, size_t capacity)
{
    size_t used = 0;
    char *next;
    out[0] = '\0';
    for (char *line = strtok_r(text, "\n", &next); line; line = strtok_r(NULL, "\n", &next)) {
        size_t length = normalize(line);
        if (!length || strcmp(line, "NODATA") == 0 || strcmp(line, "OK") == 0)
            continue;
        if (adapter_error(line)) {
            snprintf(out, capacity, "ELM327 %s", line);
            return -1;
        }
        if (length < 4 || length % 2 || !all_hex(line, length))
            continue;
        /* A single frame: PCI 0N, then N bytes. Flow control and other frames are not replies. */
        if (line[0] != '0')
            continue;
        size_t bytes = (size_t)hex_digit(line[1]);
        if (bytes == 0 || 2 + 2 * bytes > length)
            continue;
        if (append(out, capacity, &used, line + 2, 2 * bytes) < 0)
            return -1;
    }
    return 0;
}

size_t elm327_psa_frames(const char *hex, char (*frames)[17], size_t max)
{
    size_t digits = strlen(hex), bytes = digits / 2;
    if (digits % 2 || bytes < 8 || bytes > MAX_ISOTP_BYTES || !all_hex(hex, digits))
        return 0;
    size_t count = 0, offset = 12;
    if (max == 0)
        return 0;
    snprintf(frames[count++], 17, "1%03X%.12s", (unsigned)bytes, hex);
    for (unsigned sequence = 1; offset < digits; sequence = (sequence + 1) % 16) {
        if (count == max)
            return 0;
        size_t take = digits - offset < 14 ? digits - offset : 14;
        char *frame = frames[count++];
        frame[0] = '2';
        frame[1] = hex_digits[sequence];
        memcpy(frame + 2, hex + offset, take);
        for (size_t i = 2 + take; i < 16; i++)
            frame[i] = '0';
        frame[16] = '\0';
        offset += take;
    }
    return count;
}

static void emit_text(elm327_psa_emit emit, void *client, const char *text)
{
    emit(client, text, strlen(text));
}

static void emit_error(elm327_psa_emit emit, void *client)
{
    emit(client, error_reply, sizeof error_reply);
}

/* Each message of a parsed reply as its own "XXXX\r\n", as the bridge sends them. */
static void emit_messages(elm327_psa_emit emit, void *client, const char *messages)
{
    const char *line = messages;
    while (*line) {
        const char *end = strchr(line, '\n');
        size_t length = end ? (size_t)(end - line) : strlen(line);
        if (length) {
            char *copy = malloc(length + 3);
            if (copy) {
                memcpy(copy, line, length);
                memcpy(copy + length, "\r\n", 3);
                emit(client, copy, length + 2);
                free(copy);
            }
        }
        line += length + (end ? 1 : 0);
    }
}

static int setting(int tty, const char *command)
{
    char answer[64];
    if (elm327_exchange(tty, command, answer, sizeof answer, SETUP_TIMEOUT_MS) < 0)
        return -1;
    normalize(answer);
    return strcmp(answer, "OK") == 0 ? 0 : 1;
}

static int settings(int tty, const char *const *list, size_t count)
{
    for (size_t i = 0; i < count; i++) {
        int status = setting(tty, list[i]);
        if (status != 0)
            return status;
    }
    return 0;
}

struct flow { unsigned status, block_size; long delay_ns; };

/* The first flow control frame in the adapter's raw text. */
static int parse_flow(char *answer, struct flow *flow)
{
    char *next;
    for (char *line = strtok_r(answer, "\n", &next); line; line = strtok_r(NULL, "\n", &next)) {
        size_t length = normalize(line);
        if (length < 6 || length % 2 || !all_hex(line, length) || line[0] != '3')
            continue;
        flow->status = (unsigned)hex_digit(line[1]);
        flow->block_size = (unsigned)hex_value(line + 2, 2);
        long separation = hex_value(line + 4, 2);
        flow->delay_ns = separation <= 0x7F ? separation * 1000000L :
                         separation >= 0xF1 && separation <= 0xF9 ? (separation - 0xF0) * 100000L : 127000000L;
        return 0;
    }
    return -1;
}

static void pause_for(const struct flow *flow)
{
    struct timespec delay = {.tv_sec = flow->delay_ns / 1000000000L, .tv_nsec = flow->delay_ns % 1000000000L};
    while (nanosleep(&delay, &delay) < 0 && errno == EINTR)
        ;
}

/*
 * A request of more than seven bytes, sent as raw ISO-TP frames: this ELM327 v1.5 clone can't
 * segment a request itself (the bench's B6 write). Flow control from the ECU sets the block size
 * and the gap. The reply to the last frame is read with the longest adapter timeout.
 * Returns 0 with the reply messages in out, 1 with an error in out, -1 if the adapter is lost.
 */
static int send_segmented(int tty, unsigned tx, const char *hex, char *out, size_t capacity)
{
    static char frames[(MAX_ISOTP_BYTES + 6) / 7 + 1][17];
    size_t count = elm327_psa_frames(hex, frames, sizeof frames / sizeof frames[0]);
    if (!count) {
        snprintf(out, capacity, "request too long");
        return 1;
    }
    static const char *const raw[] = {"ATCAF0", "ATCFC0", "ATAT0", "ATST08", "ATR1"};
    if (settings(tty, raw, sizeof raw / sizeof raw[0]) != 0) {
        snprintf(out, capacity, "ELM327 refused raw frames");
        return -1;
    }
    char *answer = malloc(ANSWER_CAP);
    int status = answer ? 1 : -1;
    struct flow flow = {0};
    if (!answer) {
        snprintf(out, capacity, "out of memory");
    } else if (elm327_exchange(tty, frames[0], answer, ANSWER_CAP, REPLY_TIMEOUT_MS) < 0 ||
               parse_flow(answer, &flow) < 0 || flow.status != 0) {
        snprintf(out, capacity, "no ISO-TP flow control from the ECU");
    } else {
        unsigned in_block = 0;
        for (size_t i = 1; i < count; i++) {
            pause_for(&flow);
            int last = i == count - 1;
            in_block++;
            if (last) {
                if (setting(tty, "ATSTFF") != 0 ||
                    elm327_exchange_no_reply(tty, frames[i], answer, ANSWER_CAP, REPLY_TIMEOUT_MS + 2000) < 0) {
                    snprintf(out, capacity, "no reply to the last ISO-TP frame");
                    break;
                }
                status = elm327_psa_raw_messages(answer, out, capacity) < 0 ? 1 : 0;
            } else if (flow.block_size && in_block == flow.block_size) {
                if (elm327_exchange(tty, frames[i], answer, ANSWER_CAP, REPLY_TIMEOUT_MS) < 0 ||
                    parse_flow(answer, &flow) < 0 || flow.status != 0) {
                    snprintf(out, capacity, "no ISO-TP flow control after block %zu", i);
                    break;
                }
                in_block = 0;
            } else if (elm327_exchange_no_reply(tty, frames[i], answer, ANSWER_CAP, REPLY_TIMEOUT_MS) < 0) {
                snprintf(out, capacity, "ISO-TP frame %zu not sent", i);
                break;
            }
        }
    }
    free(answer);
    /* Back to native ISO-TP, as select_ecu() set it up. */
    char flow_header[12];
    snprintf(flow_header, sizeof flow_header, "ATFCSH%03X", tx);
    const char *const native[] = {"ATR1", "ATCAF1", flow_header, "ATFCSD300000", "ATFCSM1", "ATCFC1",
                                  "ATAT1", "ATST40"};
    if (settings(tty, native, sizeof native / sizeof native[0]) != 0) {
        snprintf(out, capacity, "ELM327 formatting not restored");
        return -1;
    }
    return status;
}

/* One request to the selected ECU; its replies go to the client. -1 if the adapter is lost. */
static int request(struct elm327_psa *psa, struct elm327_diag *diag, int tty, const char *hex,
                   elm327_psa_emit emit, void *client, char *messages, size_t capacity)
{
    size_t digits = strlen(hex);
    messages[0] = '\0';
    if (!diag->selected || digits < 2 || digits % 2 || !all_hex(hex, digits)) {
        emit_error(emit, client);
        return 0;
    }
    /* Like the bridge: no Tester Present between a seed request and its key. */
    if (digits >= 4 && strncmp(hex, "27", 2) == 0)
        psa->unlocking = hex_digit(hex[3]) % 2 == 1;
    int status;
    if (digits <= 14) {
        char *answer = malloc(ANSWER_CAP);
        if (!answer || elm327_exchange_no_reply(tty, hex, answer, ANSWER_CAP, REPLY_TIMEOUT_MS) < 0) {
            free(answer);
            diag->selected = 0;
            emit_error(emit, client);
            return -1;
        }
        char *copy = strdup(answer);
        status = elm327_psa_messages(answer, messages, capacity) < 0 ? 1 : 0;
        if (status && copy) {
            for (char *p = copy; *p; p++)
                if (*p == '\n')
                    *p = '|';
            fprintf(stderr, "ELM327 reply to %s not understood (%s): %.300s\n", hex, messages, copy);
        }
        free(copy);
        free(answer);
    } else {
        status = send_segmented(tty, psa->tx, hex, messages, capacity);
    }
    psa->last = now_ms();
    if (status != 0) {
        if (status < 0)
            diag->selected = 0;
        emit_error(emit, client);
        messages[0] = '\0';
        return status < 0 ? -1 : 0;
    }
    emit_messages(emit, client, messages);
    return 0;
}

/* :PIN:SV:SS as the bridge does it: session SS, seed SV, key SV+1, every reply streamed. */
static int unlock(struct elm327_psa *psa, struct elm327_diag *diag, int tty, const char *command,
                  elm327_psa_emit emit, void *client)
{
    unsigned pin, service, session;
    if (sscanf(command, ":%4x:%2x:%2x", &pin, &service, &session) != 3) {
        emit_error(emit, client);
        return 0;
    }
    psa->keepalive = session == 0xC0 ? 'K' : 'U';
    char hex[16], expect[8], messages[512];
    snprintf(hex, sizeof hex, "10%02X", session);
    snprintf(expect, sizeof expect, "50%02X", session);
    if (request(psa, diag, tty, hex, emit, client, messages, sizeof messages) < 0)
        return -1;
    if (!strstr(messages, expect))
        return 0;
    snprintf(hex, sizeof hex, "27%02X", service);
    snprintf(expect, sizeof expect, "67%02X", service);
    if (request(psa, diag, tty, hex, emit, client, messages, sizeof messages) < 0)
        return -1;
    const char *seed = strstr(messages, expect);
    if (!seed || strlen(seed) < 12 || !all_hex(seed + 4, 8))
        return 0;
    uint32_t key = elm327_psa_key((uint16_t)pin, (uint32_t)strtoul((char[9]){seed[4], seed[5], seed[6], seed[7],
                                                                          seed[8], seed[9], seed[10], seed[11], 0},
                                                                   NULL, 16));
    snprintf(hex, sizeof hex, "27%02X%08X", (service + 1) & 0xFF, key);
    return request(psa, diag, tty, hex, emit, client, messages, sizeof messages);
}

void elm327_psa_init(struct elm327_psa *psa)
{
    *psa = (struct elm327_psa){.last = now_ms()};
}

int elm327_psa_command(struct elm327_psa *psa, struct elm327_diag *diag, int tty, const char *command,
                       elm327_psa_emit emit, void *client)
{
    char messages[ANSWER_CAP / 2];
    switch (command[0]) {
    case '>': {
        /* The bridge skips anything but hex around the two IDs. */
        const char *s = command + 1;
        while (*s && hex_digit(*s) < 0)
            s++;
        char *end;
        unsigned long tx = strtoul(s, &end, 16);
        const char *colon = strchr(end, ':');
        s = colon ? colon + 1 : end;
        while (*s && hex_digit(*s) < 0)
            s++;
        unsigned long rx = colon && *s ? strtoul(s, &end, 16) : 0x800;
        char select[16], reply[160];
        snprintf(select, sizeof select, ">%03lX:%03lX", tx & 0xFFF, rx & 0xFFF);
        int status = tx <= 0x7FF && rx <= 0x7FF ? elm327_diagnostic(diag, tty, select, reply, sizeof reply) : 1;
        psa->keepalive = psa->unlocking = 0;
        if (status > 0 && strcmp(reply, "OK") == 0) {
            psa->tx = (unsigned)tx;
            psa->rx = (unsigned)rx;
            emit_text(emit, client, "OK\r\n");
            return 0;
        }
        emit_error(emit, client);
        return status < 0 ? -1 : 0;
    }
    case 'K':
        psa->keepalive = command[1] == 'U' ? 'U' : 'K';
        emit_text(emit, client, "OK\r\n");
        return 0;
    case 'S':
        psa->keepalive = 0;
        emit_text(emit, client, "OK\r\n");
        return 0;
    case 'V':
        emit_text(emit, client, "1.9");
        return 0;
    case 'W':
        emit_text(emit, client, "WOK");
        return 0;
    case 'T': case 'U': case 'N': case 'X': case 'R':
        emit_text(emit, client, "OK\r\n");
        return 0;
    case '?': {
        char ids[16];
        snprintf(ids, sizeof ids, "%03X:%03X\r\n", psa->tx, psa->rx);
        emit_text(emit, client, ids);
        return 0;
    }
    case ':':
        return unlock(psa, diag, tty, command, emit, client);
    default:
        /* LIN (L), raw frames (#) and splitting (+) have no ELM327 equivalent here. */
        if (command[0] == 'L' || command[0] == '#' || command[0] == '+') {
            emit_error(emit, client);
            return 0;
        }
        return request(psa, diag, tty, command, emit, client, messages, sizeof messages);
    }
}

int elm327_psa_idle(struct elm327_psa *psa, struct elm327_diag *diag, int tty)
{
    if (!psa->keepalive || psa->unlocking || !diag->selected || now_ms() - psa->last < ELM327_PSA_KEEPALIVE_MS)
        return 0;
    char answer[256];
    psa->last = now_ms();
    if (elm327_exchange_no_reply(tty, psa->keepalive == 'U' ? "3E00" : "3E", answer, sizeof answer,
                                 REPLY_TIMEOUT_MS) < 0) {
        diag->selected = 0;
        return -1;
    }
    return 0;
}
