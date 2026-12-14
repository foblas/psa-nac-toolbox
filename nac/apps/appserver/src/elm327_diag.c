#include "elm327_diag.h"
#include "elm327.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#define MAX_ISOTP_BYTES 4095
#define SETUP_TIMEOUT_MS 4000
#define RESPONSE_TIMEOUT_MS 3000
#define CAN_ID_MAX 0x7ff
#define FUNCTIONAL_CAN_ID 0x7df

static const char digits[] = "0123456789ABCDEF";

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

static int hex_value(const char *text, size_t count)
{
    int value = 0;
    for (size_t i = 0; i < count; i++) {
        int d = hex_digit(text[i]);
        if (d < 0)
            return -1;
        value = value * 16 + d;
    }
    return value;
}

static int payload_matches(const char *data, size_t size, const char *request)
{
    if (size == 6 && memcmp(data, "7F", 2) == 0)
        return memcmp(data + 2, request, 2) == 0;
    if (strncmp(request, "3BB1", 4) == 0)
        return size == 4 && memcmp(data, "7BB1", 4) == 0;
    size_t request_length = strlen(request);
    int service = hex_value(request, 2);
    return size >= request_length && hex_value(data, 2) == service + 0x40 &&
           memcmp(data + 2, request + 2, request_length - 2) == 0;
}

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

int elm327_parse_reply(char *text, const char *request, char *reply, size_t capacity)
{
    char pending_response[] = "7F0078";
    memcpy(pending_response + 2, request, 2);
    size_t expected = 0, used = 0;
    unsigned index = 0;
    int pending = 0;
    char *next, *line;
    for (line = strtok_r(text, "\n", &next); line; line = strtok_r(NULL, "\n", &next)) {
        size_t length = normalize(line);
        if (!length || strcmp(line, "SEARCHING...") == 0)
            continue;
        if (!expected && !used) {
            if (strcmp(line, "NODATA") == 0) {
                if (pending)
                    continue;
                snprintf(reply, capacity, "ERR No ECU response");
                return -1;
            }
            const char *error = NULL;
            if (strcmp(line, "CANERROR") == 0)
                error = "CAN ERROR";
            else if (strcmp(line, "BUSERROR") == 0)
                error = "BUS ERROR";
            else if (strcmp(line, "BUFFERFULL") == 0)
                error = "BUFFER FULL";
            else if (strcmp(line, "STOPPED") == 0)
                error = "STOPPED";
            else if (strcmp(line, "?") == 0)
                error = "rejected the request";
            if (error) {
                snprintf(reply, capacity, "ERR ELM327 %s", error);
                return -1;
            }
        }
        if (!expected && !used && length == 3) {
            int bytes = hex_value(line, length);
            if (bytes <= 7 || bytes > MAX_ISOTP_BYTES || (size_t)bytes * 2 >= capacity)
                break;
            expected = (size_t)bytes * 2;
            continue;
        }
        if (expected) {
            size_t max = index == 0 && used == 0 ? 12 : 14;
            if (length < 4 || line[1] != ':' || hex_digit(line[0]) != (int)index || used >= expected)
                break;
            const char *data = line + 2;
            size_t count = length - 2;
            if (count > max || count % 2 || strspn(data, digits) != count ||
                count < (expected - used < max ? expected - used : max))
                break;
            if (count > expected - used)
                count = expected - used;
            memcpy(reply + used, data, count);
            used += count;
            index = (index + 1) % 16;
            continue;
        }
        if (!used && strcmp(line, pending_response) == 0) {
            pending = 1;
            continue;
        }
        if (used || length < 2 || length > 14 || length % 2 || length >= capacity ||
            strspn(line, digits) != length || !payload_matches(line, length, request))
            break;
        memcpy(reply, line, length);
        used = length;
    }
    if (!line && used && (!expected || used == expected) && payload_matches(reply, used, request)) {
        reply[used] = '\0';
        return 0;
    }
    if (!line && !expected && !used && pending && capacity >= sizeof pending_response) {
        memcpy(reply, pending_response, sizeof pending_response);
        return 0;
    }
    snprintf(reply, capacity, "ERR invalid or incomplete ISO-TP reply");
    return -1;
}

static long long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int apply_settings(int tty, const char *const *settings, size_t count, char *reply, size_t capacity)
{
    long long deadline = now_ms() + SETUP_TIMEOUT_MS;
    for (size_t i = 0; i < count; i++) {
        char answer[128];
        long long left = deadline - now_ms();
        if (left <= 0 || elm327_exchange(tty, settings[i], answer, sizeof answer, (int)left) < 0) {
            snprintf(reply, capacity, "ERR ELM327 setup timed out at %s; reconnect", settings[i]);
            return -1;
        }
        normalize(answer);
        if (strcmp(answer, "OK") != 0) {
            snprintf(reply, capacity, "ERR ELM327 rejected %s", settings[i]);
            return 1;
        }
    }
    snprintf(reply, capacity, "OK");
    return 1;
}

static int select_ecu(struct elm327_diag *diag, int tty, const char *command, char *reply, size_t capacity)
{
    int tx = -1, rx = -1;
    if (strlen(command) == 8 && command[4] == ':') {
        tx = hex_value(command + 1, 3);
        rx = hex_value(command + 5, 3);
    }
    if (tx < 0 || rx < 0 || tx > CAN_ID_MAX || rx > CAN_ID_MAX || tx == rx ||
        tx == FUNCTIONAL_CAN_ID || rx == FUNCTIONAL_CAN_ID) {
        snprintf(reply, capacity, "ERR expected >TX:RX with two distinct physical 11-bit CAN IDs");
        return 1;
    }

    diag->selected = 0;
    char tx_header[12], rx_filter[12], flow_header[12];
    snprintf(tx_header, sizeof tx_header, "ATSH%03X", (unsigned)tx);
    snprintf(rx_filter, sizeof rx_filter, "ATCRA%03X", (unsigned)rx);
    snprintf(flow_header, sizeof flow_header, "ATFCSH%03X", (unsigned)tx);
    const char *const setup[] = {
        "ATE0", "ATL0", "ATS0", "ATH0", "ATSP6", "ATCAF1", "ATAL", "ATAT1", "ATST40",
        tx_header, rx_filter, flow_header, "ATFCSD300000", "ATFCSM1", "ATCFC1",
    };
    int status = apply_settings(tty, setup, sizeof setup / sizeof setup[0], reply, capacity);
    diag->selected = status > 0 && strcmp(reply, "OK") == 0;
    return status;
}

int elm327_is_diagnostic(const char *command)
{
    return command[0] == '>' || strncmp(command, "21", 2) == 0 || strncmp(command, "22", 2) == 0 ||
           strcmp(command, "10C0") == 0 || strcmp(command, "10c0") == 0 || strcmp(command, "1081") == 0 ||
           strcmp(command, "3E") == 0 || strcmp(command, "3e") == 0;
}

static int diagnostic_request(int tty, const char *request, char *reply, size_t capacity)
{
    /* The ELM327 adds up to one index and newline per seven data bytes. */
    char answer[16384];
    if (elm327_exchange(tty, request, answer, sizeof answer, RESPONSE_TIMEOUT_MS) < 0) {
        snprintf(reply, capacity, "ERR ELM327 reply timed out or link lost; reconnect");
        return -1;
    }
    elm327_parse_reply(answer, request, reply, capacity);
    return 1;
}

int elm327_diagnostic(struct elm327_diag *diag, int tty, const char *command,
                     char *reply, size_t capacity)
{
    if (command[0] == '>')
        return select_ecu(diag, tty, command, reply, capacity);
    if (!elm327_is_diagnostic(command))
        return 0;
    size_t id_digits = strncmp(command, "22", 2) == 0 ? 4 : 2;
    if (command[0] == '3')
        id_digits = 0;  /* KWP Tester Present has no identifier or subfunction. */
    if (strlen(command) != 2 + id_digits || hex_value(command + 2, id_digits) < 0) {
        snprintf(reply, capacity, "%s", id_digits == 4 ? "ERR expected 22 followed by one four-digit DID" :
                                                       "ERR expected 21 followed by one two-digit zone");
        return 1;
    }
    if (!diag->selected) {
        snprintf(reply, capacity, "ERR select an ECU first");
        return 1;
    }
    char request[7];
    memcpy(request, command, 3 + id_digits);
    normalize(request);
    int status = diagnostic_request(tty, request, reply, capacity);
    if (status < 0)
        diag->selected = 0;
    return status;
}

static int read_b1(int tty, char *reply, size_t capacity)
{
    diagnostic_request(tty, "21B1", reply, capacity);
    if (strlen(reply) != 6 || memcmp(reply, "61B1", 4) != 0)
        return -1;
    return hex_value(reply + 4, 2);
}

static int open_emfc_test(struct elm327_diag *diag, int tty, char *reply, size_t capacity)
{
    int status = select_ecu(diag, tty, ">765:665", reply, capacity);
    if (status < 0 || strcmp(reply, "OK") != 0)
        return status;
    status = diagnostic_request(tty, "10C0", reply, capacity);
    if (status < 0 || strcmp(reply, "50C0") != 0) {
        char response[88];
        snprintf(response, sizeof response, "%.87s", reply);
        snprintf(reply, capacity, "ERR opening EMF-C diagnostic session (%s)", response);
    }
    return status;
}

static int finish_emfc_test(struct elm327_diag *diag, int tty, const char *detail,
                           char *reply, size_t capacity)
{
    int status = diagnostic_request(tty, "1081", reply, capacity);
    if (status < 0)
        diag->selected = 0;
    if (strcmp(reply, "5081") != 0)
        snprintf(reply, capacity, "ERR session close unverified (%s)", detail);
    else
        snprintf(reply, capacity, "%s", detail);
    return status;
}

int elm327_test_emfc_b1(struct elm327_diag *diag, int tty, const char *saved,
                       char *reply, size_t capacity)
{
    int original = strlen(saved) == 2 ? hex_value(saved, 2) : -1;
    if (original < 0) {
        snprintf(reply, capacity, "ERR expected the saved two-digit B1 value");
        return 1;
    }

    int status = open_emfc_test(diag, tty, reply, capacity);
    if (status < 0 || strcmp(reply, "50C0") != 0)
        return status;

    char detail[160];
    diagnostic_request(tty, "2180", reply, capacity);
    if (strncmp(reply, "61809800853380", 14) != 0) {
        snprintf(detail, sizeof detail, "ERR expected EMF-C part 9800853380");
    } else if (read_b1(tty, reply, capacity) != original) {
        snprintf(detail, sizeof detail, "ERR current B1 does not match saved %02X (%.80s)",
                 (unsigned)original, reply);
    } else {
        unsigned changed = (unsigned)original ^ 0x02;
        char request[] = "3BB100", write_reply[88];
        request[4] = digits[changed >> 4];
        request[5] = digits[changed & 15];
        diagnostic_request(tty, request, reply, capacity);
        snprintf(write_reply, sizeof write_reply, "%.87s", reply);
        const struct timespec settle = {.tv_nsec = 200000000};
        nanosleep(&settle, NULL);
        int after = read_b1(tty, reply, capacity);
        if (after == original && strncmp(write_reply, "7F3B", 4) == 0 &&
            strcmp(write_reply, "7F3B78") != 0) {
            snprintf(detail, sizeof detail, "ERR change not verified (%s); original B1 %02X confirmed",
                     write_reply, (unsigned)original);
        } else if (after >= 0 && after != original && after != (int)changed) {
            snprintf(detail, sizeof detail, "ERR unexpected B1 %02X; original was %02X",
                     (unsigned)after, (unsigned)original);
        } else {
            request[4] = digits[(unsigned)original >> 4];
            request[5] = digits[(unsigned)original & 15];
            diagnostic_request(tty, request, reply, capacity);
            nanosleep(&settle, NULL);
            int restored = read_b1(tty, reply, capacity);
            if (restored != original)
                snprintf(detail, sizeof detail, "ERR restoration unverified; original B1 %02X; read-back %.80s",
                         (unsigned)original, reply);
            else if (after != (int)changed)
                snprintf(detail, sizeof detail, "ERR change unverified (%s); original B1 %02X restored",
                         write_reply, (unsigned)original);
            else
                snprintf(detail, sizeof detail, "OK B1 %02X -> %02X -> %02X verified by read-back",
                         (unsigned)original, changed, (unsigned)original);
        }
    }

    return finish_emfc_test(diag, tty, detail, reply, capacity);
}

struct flow_control {
    int block_size;
    long delay_ns;
};

static int parse_flow_control(char *answer, struct flow_control *flow)
{
    size_t length = normalize(answer);
    if (length < 6 || length > 16 || length % 2 || strspn(answer, digits) != length ||
        memcmp(answer, "30", 2) != 0)
        return -1;
    int separation = hex_value(answer + 4, 2);
    if (separation <= 0x7F)
        flow->delay_ns = separation * 1000000L;
    else if (separation >= 0xF1 && separation <= 0xF9)
        flow->delay_ns = (separation - 0xF0) * 100000L;
    else
        return -1;
    flow->block_size = hex_value(answer + 2, 2);
    return 0;
}

static void wait_for_separation(const struct flow_control *flow)
{
    struct timespec delay = {.tv_nsec = flow->delay_ns};
    while (nanosleep(&delay, &delay) < 0 && errno == EINTR)
        ;
}

static int receive_flow_control(int tty, const char *frame, struct flow_control *flow,
                               char *result, size_t capacity)
{
    char answer[128];
    if (elm327_exchange(tty, frame, answer, sizeof answer, RESPONSE_TIMEOUT_MS) < 0) {
        snprintf(result, capacity, "ERR ISO-TP flow control timed out");
        return -1;
    }
    if (parse_flow_control(answer, flow) < 0) {
        snprintf(result, capacity, "ERR expected ISO-TP Continue To Send (%.60s)", answer);
        return -1;
    }
    return 0;
}

static void parse_b6_ack(char *answer, char *result, size_t capacity)
{
    snprintf(result, capacity, "ERR no B6 write acknowledgment (%.60s)", answer);
    char *next;
    for (char *line = strtok_r(answer, "\n", &next); line; line = strtok_r(NULL, "\n", &next)) {
        size_t length = normalize(line);
        if (length < 6 || length > 16 || length % 2 || strspn(line, digits) != length)
            continue;
        if (memcmp(line, "027BB6", 6) == 0) {
            snprintf(result, capacity, "7BB6");
            return;
        }
        if (length >= 8 && memcmp(line, "037F3B", 6) == 0) {
            snprintf(result, capacity, "%.6s", line + 2);
            if (memcmp(line + 6, "78", 2) != 0)
                return;
        }
    }
}

static void write_b6_frames(int tty, const char *saved, char *result, size_t capacity)
{
    char payload[37], frame[18], answer[256];
    struct flow_control flow;
    snprintf(payload, sizeof payload, "3BB6%.32s", saved);
    /* B6 carries 16 data bytes after the service and zone. */
    snprintf(frame, sizeof frame, "1012%.12s", payload);
    long long first = now_ms();
    if (receive_flow_control(tty, frame, &flow, result, capacity) < 0)
        return;

    snprintf(frame, sizeof frame, "21%.14s", payload + 12);
    wait_for_separation(&flow);
    long long second = now_ms();
    if (flow.block_size == 1) {
        if (receive_flow_control(tty, frame, &flow, result, capacity) < 0)
            return;
    } else {
        /* No protocol reply is expected inside a block. */
        if (elm327_exchange_no_reply(tty, frame, answer, sizeof answer, RESPONSE_TIMEOUT_MS) < 0) {
            snprintf(result, capacity, "ERR first ISO-TP consecutive frame timed out");
            return;
        }
        normalize(answer);
        if (*answer && strcmp(answer, "OK") != 0 && strcmp(answer, "NODATA") != 0) {
            snprintf(result, capacity, "ERR sending first ISO-TP consecutive frame (%.60s)", answer);
            return;
        }
    }

    const char *const final_window[] = {"ATSTFF"};
    apply_settings(tty, final_window, 1, result, capacity);
    if (strcmp(result, "OK") != 0)
        return;
    snprintf(frame, sizeof frame, "22%.10s0000", payload + 26);
    wait_for_separation(&flow);
    long long third = now_ms();
    if (elm327_exchange(tty, frame, answer, sizeof answer, RESPONSE_TIMEOUT_MS) < 0) {
        snprintf(result, capacity, "ERR B6 write acknowledgment timed out");
        return;
    }
    parse_b6_ack(answer, result, capacity);
    if (strncmp(result, "ERR", 3) == 0) {
        size_t used = strlen(result);
        snprintf(result + used, capacity - used, ", frame gaps %lld/%lld ms", second - first, third - second);
    }
}

int elm327_test_emfc_b6(struct elm327_diag *diag, int tty, const char *saved,
                       char *reply, size_t capacity)
{
    if (strlen(saved) != 32) {
        snprintf(reply, capacity, "ERR expected the saved 16-byte B6 value");
        return 1;
    }
    char expected[37];
    snprintf(expected, sizeof expected, "61B6%.32s", saved);
    if (normalize(expected) != 36 || strspn(expected, digits) != 36) {
        snprintf(reply, capacity, "ERR expected the saved 16-byte B6 value");
        return 1;
    }
    int status = open_emfc_test(diag, tty, reply, capacity);
    if (status < 0 || strcmp(reply, "50C0") != 0)
        return status;

    char detail[200], write_result[128];
    diagnostic_request(tty, "2180", reply, capacity);
    if (strncmp(reply, "61809800853380", 14) != 0)
        return finish_emfc_test(diag, tty, "ERR expected EMF-C part 9800853380", reply, capacity);
    diagnostic_request(tty, "21B6", reply, capacity);
    if (strcmp(reply, expected) != 0) {
        snprintf(detail, sizeof detail, "ERR current B6 does not match the saved bytes (%.90s)", reply);
        return finish_emfc_test(diag, tty, detail, reply, capacity);
    }

    /* The bench clone rejects a response-count suffix in raw mode. */
    const char *const raw[] = {"ATCAF0", "ATCFC0", "ATAT0", "ATST08", "ATR1"};
    apply_settings(tty, raw, sizeof raw / sizeof raw[0], write_result, sizeof write_result);
    if (strcmp(write_result, "OK") == 0)
        write_b6_frames(tty, expected + 4, write_result, sizeof write_result);

    const char *const native[] = {"ATR1", "ATCAF1", "ATFCSH765", "ATFCSD300000", "ATFCSM1",
                                  "ATCFC1", "ATAT1", "ATST40"};
    apply_settings(tty, native, sizeof native / sizeof native[0], reply, capacity);
    if (strcmp(reply, "OK") != 0) {
        snprintf(reply, capacity, "ERR could not restore adapter formatting after B6 (%.110s)", write_result);
        diag->selected = 0;
        return -1;
    }

    diagnostic_request(tty, "21B6", reply, capacity);
    if (strcmp(reply, expected) != 0)
        snprintf(detail, sizeof detail, "ERR B6 read-back mismatch (%.90s), write result %.65s", reply, write_result);
    else if (strcmp(write_result, "7BB6") != 0)
        snprintf(detail, sizeof detail, "ERR B6 write unverified (%.120s). Original 16 bytes confirmed", write_result);
    else
        snprintf(detail, sizeof detail, "OK B6 write acknowledged (7BB6) and all 16 bytes verify");
    return finish_emfc_test(diag, tty, detail, reply, capacity);
}
