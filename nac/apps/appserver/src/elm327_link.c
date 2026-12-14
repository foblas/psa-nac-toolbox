#define _GNU_SOURCE
#include "elm327_link.h"
#include "elm327.h"

#include <ctype.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define CONNECT_WAIT_MS 20000
#define SWITCH_WAIT_MS 10000

static long long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void pause_ms(long long ms)
{
    struct timespec delay = {.tv_sec = ms / 1000, .tv_nsec = (ms % 1000) * 1000000};
    while (nanosleep(&delay, &delay) < 0 && errno == EINTR)
        ;
}

/* --- settings and the adapter choice (no D-Bus; unit-tested) ------------------------ */

static void trim(char *s)
{
    size_t n = strlen(s);
    while (n && isspace((unsigned char)s[n - 1]))
        s[--n] = '\0';
    size_t lead = strspn(s, " \t");
    memmove(s, s + lead, strlen(s + lead) + 1);
}

int elm327_conf_read(const char *path, char address[BT_ADDRESS_LEN], char pin[17])
{
    FILE *f = fopen(path, "r");
    if (!f)
        return -1;
    char line[160];
    while (fgets(line, sizeof line, f)) {
        char *eq = strchr(line, '=');
        if (!eq || line[0] == '#')
            continue;
        *eq = '\0';
        char *value = eq + 1;
        trim(line);
        trim(value);
        if (strcmp(line, "address") == 0 && bt_valid_address(value))
            snprintf(address, BT_ADDRESS_LEN, "%s", value);
        else if (strcmp(line, "pin") == 0 && *value && strlen(value) <= 16 &&
                 strspn(value, "0123456789") == strlen(value))
            snprintf(pin, 17, "%s", value);
    }
    fclose(f);
    return 0;
}

int elm327_conf_write_address(const char *path, const char *address)
{
    char kept[2048] = "", line[160];
    size_t used = 0;
    FILE *f = fopen(path, "r");
    if (f) {
        while (fgets(line, sizeof line, f)) {
            char key[160];
            snprintf(key, sizeof key, "%s", line);
            char *eq = strchr(key, '=');
            if (eq) {
                *eq = '\0';
                trim(key);
                if (strcmp(key, "address") == 0)
                    continue;
            }
            size_t n = strlen(line);
            if (used + n + 1 >= sizeof kept)
                break;
            memcpy(kept + used, line, n + 1);
            used += n;
        }
        fclose(f);
    }
    char temp[256];
    /* The folder may not exist yet on a fresh NAC. */
    snprintf(temp, sizeof temp, "%s", path);
    char *slash = strrchr(temp, '/');
    if (slash && slash != temp) {
        *slash = '\0';
        mkdir(temp, 0755);
    }
    snprintf(temp, sizeof temp, "%s.new", path);
    f = fopen(temp, "w");
    if (!f)
        return -1;
    int ok = fprintf(f, "address=%s\n%s", address, kept) > 0;
    ok = fclose(f) == 0 && ok;
    return ok && rename(temp, path) == 0 ? 0 : -1;
}

static int obd_like(const char *name)
{
    static const char *const words[] = {"OBD", "ELM", "V-LINK", "VLINK", "VGATE", "KONNWEI", "ICAR",
                                        "OBDLINK", "CAN"};
    for (size_t i = 0; i < sizeof words / sizeof words[0]; i++) {
        if (strcasestr(name, words[i]))
            return 1;
    }
    return 0;
}

int elm327_choose_adapter(const struct bt_devices *paired, char address[BT_ADDRESS_LEN])
{
    /* Right after a boot the paired list may not mark the adapter as SPP yet: then its name. */
    for (int by_name = 0; by_name < 2; by_name++) {
        const char *found = NULL;
        int count = 0;
        for (size_t i = 0; i < paired->count; i++) {
            const struct bt_device *d = &paired->items[i];
            if (by_name ? obd_like(d->name) : d->spp) {
                found = d->address;
                count++;
            }
        }
        if (count == 1) {
            snprintf(address, BT_ADDRESS_LEN, "%s", found);
            return 0;
        }
        if (count > 1)
            return -1;
    }
    return -1;
}

/* --- the link ------------------------------------------------------------------------ */

static void note(struct elm327_link *link, elm327_link_log log, const char *fmt, ...)
{
    char text[sizeof link->status];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    if (strcmp(text, link->status) != 0 && log)
        log(text);
    memcpy(link->status, text, sizeof text);
}

static void close_tty(struct elm327_link *link)
{
    if (link->tty >= 0)
        close(link->tty);
    link->tty = -1;
    link->diag.selected = 0;
}

void elm327_link_init(struct elm327_link *link, const char *configured, const char *conf)
{
    *link = (struct elm327_link){.tty = -1, .configured = configured, .conf = conf ? conf : ELM327_CONF};
}

void elm327_link_close(struct elm327_link *link)
{
    close_tty(link);
    if (link->bt_open)
        bt_close(&link->bt);
    link->bt_open = 0;
}

void elm327_link_lost(struct elm327_link *link)
{
    close_tty(link);
    link->status[0] = '\0';  /* so the recovery's steps and "ready" are logged again */
}

static int wait_enabled(struct elm327_link *link, int on)
{
    long long until = now_ms() + SWITCH_WAIT_MS;
    while (now_ms() < until) {
        if (bt_enabled(&link->bt) == on)
            return 0;
        pause_ms(300);
    }
    return -1;
}

static int is_paired(struct elm327_link *link, const char *address)
{
    struct bt_devices paired;
    if (bt_paired(&link->bt, &paired) < 0)
        return -1;
    for (size_t i = 0; i < paired.count; i++) {
        if (strcasecmp(paired.items[i].address, address) == 0)
            return 1;
    }
    return 0;
}

static int choose(struct elm327_link *link)
{
    if (link->configured) {
        snprintf(link->address, sizeof link->address, "%s", link->configured);
        return 0;
    }
    char remembered[BT_ADDRESS_LEN] = "", pin[17] = ELM327_DEFAULT_PIN;
    elm327_conf_read(link->conf, remembered, pin);
    if (remembered[0]) {
        snprintf(link->address, sizeof link->address, "%s", remembered);
        return 0;
    }
    struct bt_devices paired;
    if (bt_paired(&link->bt, &paired) == 0 && elm327_choose_adapter(&paired, link->address) == 0)
        return 0;
    return -1;
}

int elm327_link_ensure(struct elm327_link *link, int budget_ms, elm327_link_log log)
{
    long long deadline = now_ms() + budget_ms;
    if (link->tty >= 0 && link->bt_open && bt_link_status(&link->bt, link->address) == 1)
        return 0;
    close_tty(link);
    char pin[17] = ELM327_DEFAULT_PIN, ignored[BT_ADDRESS_LEN];
    elm327_conf_read(link->conf ? link->conf : ELM327_CONF, ignored, pin);
    int switched = 0, cycled = 0, repaired = 0, refused = 0, unanswered = 0, silent = 0;
    while (now_ms() < deadline) {
        if (!link->bt_open) {
            if (bt_open(&link->bt) < 0) {
                note(link, log, "the NAC's D-Bus can't be reached");
                pause_ms(2000);
                continue;
            }
            link->bt_open = 1;
        }
        int on = bt_enabled(&link->bt);
        if (on < 0) {
            note(link, log, "the Bluetooth manager isn't answering");
            bt_close(&link->bt);
            link->bt_open = 0;
            pause_ms(2000);
            continue;
        }
        if (on == 0) {
            if (switched++ >= 3) {
                note(link, log, "Bluetooth stays off: check the NAC's Bluetooth setting");
                return -1;
            }
            note(link, log, "Bluetooth is off: switching it on");
            bt_set_enabled(&link->bt, 1);
            wait_enabled(link, 1);
            continue;
        }
        if (!link->address[0] && choose(link) < 0) {
            note(link, log, "no ELM327 is paired: pair it once (F12, or -E with its address)");
            return -1;
        }
        int paired = is_paired(link, link->address);
        if (paired == 0) {
            if (repaired++ >= 2) {
                note(link, log, "pairing %s failed: is the adapter on, free, and its PIN %s?", link->address, pin);
                return -1;
            }
            note(link, log, "%s isn't paired: pairing with PIN %s", link->address, pin);
            if (bt_pair_with_pin(&link->bt, link->address, pin) < 0)
                pause_ms(2000);
            continue;
        }
        if (bt_prepare_peer(&link->bt, link->address) != 0) {
            note(link, log, "%s not found yet (just after a boot this takes a few minutes; else is the adapter "
                 "on and in range?)", link->address);
            pause_ms(3000);
            continue;
        }
        int up = bt_connect_once(&link->bt, link->address, CONNECT_WAIT_MS);
        if (up == 0) {
            refused++;
            note(link, log, "%s refused the connection (busy with another device, or out of range?)",
                 link->address);
            if (refused == 3 && !repaired) {
                /* A pairing replaced on the adapter can also be refused: pair again. */
                note(link, log, "%s keeps refusing: pairing it again", link->address);
                bt_remove(&link->bt, link->address);
                pause_ms(2000);
                repaired++;
                continue;
            }
            pause_ms(3000);
            continue;
        }
        if (up < 0) {
            if (++unanswered >= 2 && !cycled) {
                note(link, log, "the Bluetooth service ignores connect requests: switching Bluetooth off and on");
                bt_set_enabled(&link->bt, 0);
                wait_enabled(link, 0);
                bt_set_enabled(&link->bt, 1);
                wait_enabled(link, 1);
                cycled = 1;
                unanswered = 0;
            } else {
                note(link, log, "connecting to %s: no answer yet, trying again", link->address);
            }
            continue;
        }
        char reply[160];
        link->tty = elm327_open(&link->bt, reply, sizeof reply);
        if (link->tty < 0) {
            silent++;
            if (silent == 1) {
                note(link, log, "%s connected but silent: reconnecting", link->address);
                bt_disconnect(&link->bt, link->address);
                continue;
            }
            if (silent == 2 && repaired < 2) {
                /* The adapter keeps one pairing: after a PC paired with it, the NAC's old pairing
                 * still connects but carries nothing. */
                note(link, log, "%s still silent: its pairing was probably replaced by another device; "
                     "pairing again", link->address);
                bt_disconnect(&link->bt, link->address);
                bt_remove(&link->bt, link->address);
                pause_ms(2000);
                repaired++;
                continue;
            }
            note(link, log, "%s connects but its ELM327 doesn't answer (power, or another device's pairing?)",
                 link->address);
            return -1;
        }
        if (!link->configured) {
            char remembered[BT_ADDRESS_LEN] = "", stored_pin[17] = "";
            elm327_conf_read(link->conf, remembered, stored_pin);
            if (strcasecmp(remembered, link->address) != 0 && elm327_conf_write_address(link->conf, link->address) < 0)
                note(link, log, "can't remember %s in %s", link->address, link->conf);
        }
        link->checked = now_ms();
        note(link, log, "%s ready (%s)", link->address, reply);
        return 0;
    }
    if (!link->status[0])
        note(link, log, "%s not ready in time", link->address[0] ? link->address : "the ELM327");
    return -1;
}

void elm327_link_check(struct elm327_link *link, int interval_ms)
{
    if (link->tty < 0 || now_ms() - link->checked < interval_ms)
        return;
    link->checked = now_ms();
    char reply[64];
    if (bt_link_status(&link->bt, link->address) != 1 ||
        elm327_exchange(link->tty, "ATI", reply, sizeof reply, 3000) < 0)
        elm327_link_lost(link);
}
