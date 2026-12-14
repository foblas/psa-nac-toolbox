#define _GNU_SOURCE
#include "elm327.h"
#include "bluetooth.h"
#include "elm327_diag.h"
#include "elm327_psa.h"
#include "elm327_link.h"

#include <assert.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

static void test_diagnostic_replies(void)
{
    const struct {
        const char *input;
        const char *output;
        int ok;
    } cases[] = {
        {"62 f1 90 01", "62F19001", 1},
        {"7F 22 31", "7F2231", 1},
        {"7F2278\n62F19001", "62F19001", 1},
        {"7F2278\nNO DATA", "7F2278", 1},
        {"00B\n0: 62 F1 90 AA BB CC\n1: DD EE FF 11 22 00 00", "62F190AABBCCDDEEFF1122", 1},
        {"00B\n0: 62F190AABBCC", "ERR invalid or incomplete ISO-TP reply", 0},
        {"00B\n0: 62F190AABBCC\n2: DDEEFF1122", "ERR invalid or incomplete ISO-TP reply", 0},
        {"00B\n0: 62F190AABBCC\n1: DDEEFF11", "ERR invalid or incomplete ISO-TP reply", 0},
        {"62F19101", "ERR invalid or incomplete ISO-TP reply", 0},
        {"62F19001\n62F19002", "ERR invalid or incomplete ISO-TP reply", 0},
        {"SEARCHING...\nNO DATA", "ERR No ECU response", 0},
        {"CAN ERROR", "ERR ELM327 CAN ERROR", 0},
    };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        char input[128], reply[128];
        snprintf(input, sizeof input, "%s", cases[i].input);
        assert((elm327_parse_reply(input, "22F190", reply, sizeof reply) == 0) == cases[i].ok);
        assert(strcmp(reply, cases[i].output) == 0);
    }
    struct elm327_diag diag = {0};
    char reply[128];
    assert(elm327_diagnostic(&diag, -1, "22F190", reply, sizeof reply) == 1);
    assert(strcmp(reply, "ERR select an ECU first") == 0);
    assert(elm327_diagnostic(&diag, -1, ">7DF:7E8", reply, sizeof reply) == 1);
    assert(strstr(reply, "ERR expected >TX:RX"));
    assert(elm327_diagnostic(&diag, -1, "22F19000", reply, sizeof reply) == 1);
    assert(strstr(reply, "ERR expected 22"));
    assert(elm327_diagnostic(&diag, -1, "218000", reply, sizeof reply) == 1);
    assert(strstr(reply, "ERR expected 21"));
    assert(elm327_diagnostic(&diag, -1, "10C0", reply, sizeof reply) == 1);
    assert(strcmp(reply, "ERR select an ECU first") == 0);
    assert(elm327_is_diagnostic("1081"));
    assert(elm327_is_diagnostic("3E"));
    assert(!elm327_is_diagnostic("3E01"));
    assert(!elm327_is_diagnostic("3E80"));
    assert(!elm327_is_diagnostic("1002"));
    assert(!elm327_is_diagnostic("2781"));
    assert(!elm327_is_diagnostic("3B8000"));
    assert(!elm327_is_diagnostic("3BB102"));
    assert(!elm327_is_diagnostic("2EF19001"));
    assert(!elm327_is_diagnostic("ATSH7E0"));
}

static void test_kwp_replies(void)
{
    const struct {
        const char *request;
        const char *input;
        const char *output;
        int ok;
    } cases[] = {
        {"10C0", "50 C0", "50C0", 1},
        {"1081", "5081", "5081", 1},
        {"10C0", "5081", "ERR invalid or incomplete ISO-TP reply", 0},
        {"3E", "7E", "7E", 1},
        {"3E", "7F3E12", "7F3E12", 1},
        {"3E", "NO DATA", "ERR No ECU response", 0},
        {"3BB102", "7B B1", "7BB1", 1},
        {"3BB102", "7F3B33", "7F3B33", 1},
        {"21C0", "61C001", "61C001", 1},
        {"2180", "7F2178\nNO DATA", "7F2178", 1},
        {"2180", "7F2131", "7F2131", 1},
        {"2180", "7F2231", "ERR invalid or incomplete ISO-TP reply", 0},
        {"2180", "018\n0:618098008533\n1:80007B98008533\n2:80015200000C40\n3:44628499",
         "61809800853380007B9800853380015200000C4044628499", 1},
        {"2180", "018\n0:618098008533\n1:80007B98008533\n2:80015200000C40",
         "ERR invalid or incomplete ISO-TP reply", 0},
    };
    for (size_t i = 0; i < sizeof cases / sizeof cases[0]; i++) {
        char input[128], reply[128];
        snprintf(input, sizeof input, "%s", cases[i].input);
        assert((elm327_parse_reply(input, cases[i].request, reply, sizeof reply) == 0) == cases[i].ok);
        assert(strcmp(reply, cases[i].output) == 0);
    }
}

static void check_request(int master, const char *expected, const char *reply)
{
    for (size_t i = 0; expected[i]; i++) {
        char ch;
        assert(read(master, &ch, 1) == 1 && ch == expected[i]);
    }
    char cr;
    assert(read(master, &cr, 1) == 1 && cr == '\r');
    assert(write(master, reply, strlen(reply)) == (ssize_t)strlen(reply));
}

static void open_emfc_fixture(int master)
{
    const char *const setup[] = {
        "ATE0", "ATL0", "ATS0", "ATH0", "ATSP6", "ATCAF1", "ATAL", "ATAT1", "ATST40",
        "ATSH765", "ATCRA665", "ATFCSH765", "ATFCSD300000", "ATFCSM1", "ATCFC1",
    };
    for (size_t i = 0; i < sizeof setup / sizeof setup[0]; i++)
        check_request(master, setup[i], "OK\r>");
    check_request(master, "10C0", "50C0\r>");
    check_request(master, "2180", "61809800853380\r>");
}

static void test_emfc_write(int master, int tty, int mode)
{
    /* Exercise a lost acknowledgment, changed baseline, unreadable
       read-back, a rejection, and an acknowledged but unchanged value. */
    pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        alarm(8);
        open_emfc_fixture(master);
        check_request(master, "21B1", mode == 1 ? "61B103\r>" : "61B101\r>");
        if (mode == 3) {
            check_request(master, "3BB103", "7F3B33\r>");
            check_request(master, "21B1", "61B101\r>");
        } else if (mode != 1) {
            check_request(master, "3BB103", mode == 4 ? "7BB1\r>" : "NO DATA\r>");
            const char *response = mode == 2 ? "NO DATA\r>" : mode == 4 ? "61B101\r>" : "61B103\r>";
            check_request(master, "21B1", response);
            check_request(master, "3BB101", "7BB1\r>");
            check_request(master, "21B1", "61B101\r>");
        }
        check_request(master, "1081", "5081\r>");
        _exit(0);
    }
    struct elm327_diag diag = {0};
    char reply[256];
    assert(elm327_test_emfc_b1(&diag, tty, "01", reply, sizeof reply) == 1);
    if (mode == 0)
        assert(strcmp(reply, "OK B1 01 -> 03 -> 01 verified by read-back") == 0);
    else if (mode == 1)
        assert(strstr(reply, "ERR current B1 does not match saved 01"));
    else if (mode == 2 || mode == 4)
        assert(strstr(reply, "original B1 01 restored"));
    else
        assert(strstr(reply, "7F3B33); original B1 01 confirmed"));
    int status;
    assert(waitpid(child, &status, 0) == child && status == 0);
}

enum b6_test { UNLIMITED_BLOCK, ONE_FRAME_BLOCK, FLOW_CONTROL_TIMEOUT, WRITE_ACK_MISSING };

static void test_multiframe_write(int master, int tty, enum b6_test mode)
{
    const char baseline[] = "012\r0:61B600000001\r1:02060B121D293A\r2:5070A6EFFF\r>";
    pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        alarm(9);
        open_emfc_fixture(master);
        check_request(master, "21B6", baseline);
        const char *const raw[] = {"ATCAF0", "ATCFC0", "ATAT0", "ATST08", "ATR1"};
        for (size_t i = 0; i < sizeof raw / sizeof raw[0]; i++)
            check_request(master, raw[i], "OK\r>");
        const char *flow = "300000\r>";
        if (mode == ONE_FRAME_BLOCK)
            flow = "30 01 00\r>";
        else if (mode == FLOW_CONTROL_TIMEOUT)
            flow = "";
        check_request(master, "10123BB600000001", flow);
        if (mode == ONE_FRAME_BLOCK) {
            struct timespec before, after;
            clock_gettime(CLOCK_MONOTONIC, &before);
            check_request(master, "2102060B121D293A", "300014\r>");
            check_request(master, "ATSTFF", "OK\r>");
            check_request(master, "225070A6EFFF0000", "037F3B7800000000\r027BB60000000000\r>");
            clock_gettime(CLOCK_MONOTONIC, &after);
            assert((after.tv_sec - before.tv_sec) * 1000000000L + after.tv_nsec - before.tv_nsec >= 20000000L);
        } else if (mode != FLOW_CONTROL_TIMEOUT) {
            check_request(master, "2102060B121D293A", mode == WRITE_ACK_MISSING ? "\r>" : "NO DATA\r>");
            check_request(master, "ATSTFF", "OK\r>");
            check_request(master, "225070A6EFFF0000", mode == WRITE_ACK_MISSING ? "NO DATA\r>" : "027BB6\r>");
        }
        const char *const native[] = {"ATR1", "ATCAF1", "ATFCSH765", "ATFCSD300000", "ATFCSM1",
                                      "ATCFC1", "ATAT1", "ATST40"};
        for (size_t i = 0; i < sizeof native / sizeof native[0]; i++)
            check_request(master, native[i], "OK\r>");
        check_request(master, "21B6", baseline);
        check_request(master, "1081", "5081\r>");
        _exit(0);
    }
    struct elm327_diag diag = {0};
    char reply[256];
    const char *saved = "0000000102060B121D293A5070A6EFFF";
    assert(elm327_test_emfc_b6(&diag, tty, saved, reply, sizeof reply) == 1);
    if (mode == FLOW_CONTROL_TIMEOUT)
        assert(strstr(reply, "flow control timed out"));
    else if (mode == WRITE_ACK_MISSING)
        assert(strstr(reply, "write unverified") && strstr(reply, "Original 16 bytes confirmed"));
    else
        assert(strcmp(reply, "OK B6 write acknowledged (7BB6) and all 16 bytes verify") == 0);
    int status;
    assert(waitpid(child, &status, 0) == child && status == 0);
}

/* The PSA key against PyPSADiag's SeedKeyAlgorithm and real seed/key pairs. */
static void test_psa_key(void)
{
    static const struct { uint16_t pin; uint32_t seed, key; } vectors[] = {
        {0xD91C, 0x12345678U, 0x57F61D6FU},
        {0xD91C, 0xDEADBEEFU, 0x15D56FE5U},
        {0x0000, 0x00000000U, 0x00000000U},
        {0xFFFF, 0xFFFFFFFFU, 0x75DB75CFU},
        {0xB4D2, 0x8F01A3C7U, 0x5BFC2BFBU},
        {0x52E6, 0xF2A74DE4U, 0x77FB7FF2U},
        {0x269E, 0x6513270EU, 0x33B77DDFU},
        {0xA6A3, 0x0C5C7FD0U, 0x7EB75FAAU},
        {0x128B, 0xD23F0824U, 0x58A336E3U},
        {0x892F, 0x1818E811U, 0x7F4758D7U},
        {0x5D9D, 0x9531985DU, 0x7E1E3FAFU},
        {0x0ED9, 0xE8E25D94U, 0x2EFF775FU},
        {0x81E7, 0x36F675CCU, 0x1FF53BFDU},
        {0x0999, 0x1600A35AU, 0x7FFF6D7EU},
        {0x6F03, 0x6B0D549BU, 0x6F9B3F3FU},
        {0x11E2, 0x3D9C1724U, 0x7EDD7FF6U},
        {0x1738, 0x8D116ECEU, 0x667D1BFBU},
        {0x6CAD, 0x0F21DDB6U, 0x775547FBU},
        {0xD3AC, 0x90C192CFU, 0x3EFA2F6FU},
        {0x1FB1, 0xF28C105DU, 0x39F35FAFU},
        {0x3926, 0xA170B338U, 0x6F6E5A9FU},
        {0xA09F, 0x953F48F1U, 0x4DAD67FFU},
        {0xF29D, 0x0FD630F1U, 0x5FBE774FU},
        {0x93BD, 0x95E60AF5U, 0x4BDF57FEU},
        {0x658C, 0x0CB1E29CU, 0x5FFF6AF7U},
        {0xF9EB, 0x3898D190U, 0x7EFB6FBFU},
        {0x0BEC, 0x8E81973EU, 0x3DBF6768U},
        {0xDBC4, 0x2217BEADU, 0x75F74FFFU},
        {0x4A23, 0x6B4CB242U, 0x2FA76CDBU},
        {0x24ED, 0x8A6A63ECU, 0x762677F6U},
        {0x1E27, 0x92276658U, 0x30BF7AF7U},
        {0x4EF8, 0x8F6D0558U, 0x2FFF37FEU},
        {0xD0ED, 0xAE97BA94U, 0x3FFE68FEU},
        {0x2E44, 0x1A61DBE2U, 0x6FEA74FBU},
        {0x94E3, 0x923A7369U, 0x3FEE7F1FU},
        {0xA38F, 0x301850C5U, 0x3EFD6BDAU},
        {0x5F55, 0x18F135D2U, 0x69FF7BF4U},
        {0x8C38, 0xB64CE422U, 0x763579FFU},
        {0x1012, 0x907A70C3U, 0x0F9F55F7U},
        {0x0F42, 0x9E7769B1U, 0x7FF52EFBU},
        {0x34B9, 0x7F150524U, 0x6F791BFEU},
        {0xAE2E, 0x881ED162U, 0x43AF7BCEU},
        {0x6D76, 0xC6F87718U, 0x1FDD1DFFU},
        {0x506B, 0x7731AF10U, 0x37F56DD7U},
        {0x95E7, 0xEC66A787U, 0x773736DDU},
        /* Real pairs from PyPSADiag's SeedKeyAlgorithm.trySeed. */
        {0x50A6, 0x242F6A10U, 0x5ADF35FEU}, {0x50A6, 0x6B0A71E0U, 0x59F77DC3U},
        {0xD91C, 0x11BF5E67U, 0x17D83D3FU}, {0xB6F0, 0x288071B2U, 0x759F6DB3U},
        {0xEFCA, 0x00370AD3U, 0x56FC7F9BU},
    };
    for (size_t i = 0; i < sizeof vectors / sizeof vectors[0]; i++)
        assert(elm327_psa_key(vectors[i].pin, vectors[i].seed) == vectors[i].key);
}

static void test_psa_replies(void)
{
    char text[512], out[512];
    /* Auto-formatted text: a pending reply, then a reply in four indexed blocks. */
    snprintf(text, sizeof text, "7F 21 78\n018\n0: 61 80 98 00 85 33\n1: 80 00 7B 98 00 85 33\n"
             "2: 80 01 52 00 00 0C 40\n3: 44 62 84 99");
    assert(elm327_psa_messages(text, out, sizeof out) == 0);
    assert(strcmp(out, "7F2178\n61809800853380007B9800853380015200000C4044628499\n") == 0);
    snprintf(text, sizeof text, "SEARCHING...\nNO DATA");
    assert(elm327_psa_messages(text, out, sizeof out) == 0 && out[0] == '\0');
    snprintf(text, sizeof text, "6783 12 34 56 78");
    assert(elm327_psa_messages(text, out, sizeof out) == 0 && strcmp(out, "678312345678\n") == 0);
    snprintf(text, sizeof text, "CAN ERROR");
    assert(elm327_psa_messages(text, out, sizeof out) == -1 && strstr(out, "CANERROR"));
    snprintf(text, sizeof text, "018\n0: 61 80 98 00 85 33\n1: 80 00 7B 98 00 85 33");
    assert(elm327_psa_messages(text, out, sizeof out) == -1);
    /* Raw frames: flow control skipped, single frames without their PCI. */
    snprintf(text, sizeof text, "30 00 00 00 00 00 00 00\n03 7F 3B 78 00 00 00 00\n02 7B B6 00 00 00 00 00");
    assert(elm327_psa_raw_messages(text, out, sizeof out) == 0 && strcmp(out, "7F3B78\n7BB6\n") == 0);
}

static void test_psa_frames(void)
{
    char frames[8][17];
    /* B6 with 16 data bytes: 18 bytes, as the bench write sent it. */
    const char *b6 = "3BB6000102030405060708090A0B0C0D0E0F";
    assert(elm327_psa_frames(b6, frames, 8) == 3);
    assert(strcmp(frames[0], "10123BB600010203") == 0);
    assert(strcmp(frames[1], "210405060708090A") == 0);
    assert(strcmp(frames[2], "220B0C0D0E0F0000") == 0);
    assert(elm327_psa_frames("3BB600", frames, 8) == 0);   /* fits one frame */
    assert(elm327_psa_frames("3BB6000102030405", frames, 8) == 2);
    assert(strcmp(frames[0], "10083BB600010203") == 0);
    assert(strcmp(frames[1], "2104050000000000") == 0);
    char big[2 * 120 + 1];
    for (size_t i = 0; i < 240; i++)
        big[i] = "0123456789ABCDEF"[i % 16];
    big[240] = '\0';
    assert(elm327_psa_frames(big, frames, 8) == 0);        /* more frames than room */
}

static void test_link_settings(void)
{
    char path[] = "/tmp/test_elm327_conf_XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0);
    const char text[] = "# ELM327\npin = 0000\naddress=00:1D:A5:06:58:A8\nother=1\n";
    assert(write(fd, text, sizeof text - 1) == (ssize_t)sizeof text - 1);
    close(fd);
    char address[BT_ADDRESS_LEN] = "", pin[17] = "1234";
    assert(elm327_conf_read(path, address, pin) == 0);
    assert(strcmp(address, "00:1D:A5:06:58:A8") == 0 && strcmp(pin, "0000") == 0);
    /* The address line is replaced, the other lines are kept. */
    assert(elm327_conf_write_address(path, "11:22:33:44:55:66") == 0);
    address[0] = '\0';
    snprintf(pin, sizeof pin, "1234");
    assert(elm327_conf_read(path, address, pin) == 0);
    assert(strcmp(address, "11:22:33:44:55:66") == 0 && strcmp(pin, "0000") == 0);
    FILE *f = fopen(path, "r");
    char all[256] = "";
    assert(f && fread(all, 1, sizeof all - 1, f) > 0);
    fclose(f);
    assert(strstr(all, "other=1") && strstr(all, "# ELM327") && !strstr(all, "58:A8"));
    unlink(path);
    /* No file: nothing changes. */
    snprintf(pin, sizeof pin, "1234");
    assert(elm327_conf_read("/tmp/does-not-exist-elm327.conf", address, pin) == -1 && strcmp(pin, "1234") == 0);
}

static void test_choose_adapter(void)
{
    struct bt_devices paired = {.count = 2};
    snprintf(paired.items[0].name, sizeof paired.items[0].name, "OnePlus Nord2 5G");
    snprintf(paired.items[0].address, BT_ADDRESS_LEN, "D0:49:7C:41:C1:3C");
    snprintf(paired.items[1].name, sizeof paired.items[1].name, "OBDII");
    snprintf(paired.items[1].address, BT_ADDRESS_LEN, "00:1D:A5:06:58:A8");
    char address[BT_ADDRESS_LEN];
    /* After a boot no device is marked SPP yet: the OBD-like name decides. */
    assert(elm327_choose_adapter(&paired, address) == 0 && strcmp(address, "00:1D:A5:06:58:A8") == 0);
    /* The only SPP device wins over names. */
    paired.items[0].spp = 1;
    assert(elm327_choose_adapter(&paired, address) == 0 && strcmp(address, "D0:49:7C:41:C1:3C") == 0);
    /* Two candidates: no guess. */
    paired.items[1].spp = 1;
    assert(elm327_choose_adapter(&paired, address) == -1);
    paired.count = 0;
    assert(elm327_choose_adapter(&paired, address) == -1);
}

int main(void)
{
    test_link_settings();
    test_choose_adapter();
    test_psa_key();
    test_psa_replies();
    test_psa_frames();
    test_diagnostic_replies();
    test_kwp_replies();
    assert(bt_valid_address("00:11:22:33:44:55"));
    assert(!bt_valid_address("00:11:22:33:44:GG"));

    int master = posix_openpt(O_RDWR | O_NOCTTY);
    assert(master >= 0 && grantpt(master) == 0 && unlockpt(master) == 0);
    const char *name = ptsname(master);
    assert(name);
    int tty = open(name, O_RDWR | O_NOCTTY | O_NONBLOCK);
    assert(tty >= 0);
    struct termios mode;
    assert(tcgetattr(tty, &mode) == 0);
    cfmakeraw(&mode);
    assert(tcsetattr(tty, TCSANOW, &mode) == 0);

    pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        char command[4];
        for (size_t i = 0; i < sizeof command; i++)
            assert(read(master, &command[i], 1) == 1);
        assert(memcmp(command, "ATI\r", 4) == 0);
        assert(write(master, "AT", 2) == 2);
        usleep(20000);
        assert(write(master, "I\r\rELM", 6) == 6);
        usleep(20000);
        static const char tail[] = "327 v1.5\r\n>";
        assert(write(master, tail, sizeof tail - 1) == (ssize_t)sizeof tail - 1);
        _exit(0);
    }

    char reply[128];
    assert(elm327_exchange(tty, "ATI", reply, sizeof reply, 1000) == 0);
    assert(strcmp(reply, "ELM327 v1.5") == 0);
    int status;
    assert(waitpid(child, &status, 0) == child && status == 0);
    for (int mode = 0; mode < 5; mode++)
        test_emfc_write(master, tty, mode);
    test_multiframe_write(master, tty, UNLIMITED_BLOCK);
    test_multiframe_write(master, tty, ONE_FRAME_BLOCK);
    test_multiframe_write(master, tty, FLOW_CONTROL_TIMEOUT);
    test_multiframe_write(master, tty, WRITE_ACK_MISSING);
    assert(elm327_exchange(tty, "ATRV", reply, sizeof reply, 40) == -1);
    close(tty);
    close(master);
    puts("ELM327 serial tests passed");
    return 0;
}
