#include "elm327_api.h"
#include "elm327.h"

#include <stdio.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

static void string_json(char *out, size_t space, const char *value)
{
    char *end = out + space - 2;
    *out++ = '"';
    for (const unsigned char *p = (const unsigned char *)value; *p && out < end; p++) {
        if (*p == '"' || *p == '\\') {
            if (end - out < 2)
                break;
            *out++ = '\\';
        }
        *out++ = *p < 32 ? ' ' : (char)*p;
    }
    *out++ = '"';
    *out = '\0';
}

static void status_json(char *reply, const char *state, const char *address, const char *message)
{
    char notice[1024];
    string_json(notice, sizeof notice, message);
    snprintf(reply, ELM327_REPLY_CAP,
             "{\"type\":\"result\",\"state\":\"%s\",\"address\":\"%s\",\"message\":%s}",
             state, address, notice);
}

static int has_device(const struct bt_devices *devices, const char *address)
{
    for (size_t i = 0; i < devices->count; i++) {
        if (strcasecmp(devices->items[i].address, address) == 0)
            return 1;
    }
    return 0;
}

static void list_json(char *reply, const struct bt_devices *devices, const struct bt_devices *paired,
                      const char *state)
{
    size_t used = (size_t)snprintf(reply, ELM327_REPLY_CAP,
        "{\"type\":\"result\",\"state\":\"%s\",\"devices\":[", state);
    for (size_t i = 0; i < devices->count; i++) {
        const struct bt_device *device = &devices->items[i];
        char name[2 * sizeof device->name + 2];
        string_json(name, sizeof name, device->name);
        int n = snprintf(reply + used, ELM327_REPLY_CAP - used,
            "%s{\"address\":\"%s\",\"name\":%s,\"spp\":%s,\"paired\":%s}",
            i ? "," : "", device->address, name, device->spp ? "true" : "false",
            has_device(paired, device->address) ? "true" : "false");
        if (n < 0 || (size_t)n >= ELM327_REPLY_CAP - used - 2) {
            status_json(reply, "error", "", "Device list exceeds the response limit");
            return;
        }
        used += (size_t)n;
    }
    memcpy(reply + used, "]}", 3);
}

static void close_tty(struct elm327_session *s)
{
    if (s->tty >= 0)
        close(s->tty);
    s->tty = -1;
    s->diag.selected = 0;
}

int elm327_session_open(struct elm327_session *s, const char *configured, int bench)
{
    *s = (struct elm327_session){.tty = -1, .configured = configured, .bench = bench};
    return bt_open(&s->bt);
}

void elm327_session_close(struct elm327_session *s)
{
    close_tty(s);
    bt_close(&s->bt);
}

int elm327_is_bench_test(const char *command)
{
    return strncmp(command, "test-emfc-b1 ", sizeof "test-emfc-b1 " - 1) == 0 ||
           strncmp(command, "test-emfc-b6 ", sizeof "test-emfc-b6 " - 1) == 0;
}

/* With Bluetooth off the manager rejects every call, which would otherwise surface only as
 * an unexplained connection or scan failure. Only a definite "off" stops the command. */
static int bluetooth_off(struct elm327_session *s, const char *address, char *reply, int legacy)
{
    if (bt_enabled(&s->bt) != 0)
        return 0;
    if (legacy)
        snprintf(reply, ELM327_REPLY_CAP, "ERR Bluetooth is off on the NAC");
    else
        status_json(reply, "error", address,
                    "Bluetooth is off on the NAC. Turn it on in the NAC's Bluetooth settings, then try again");
    return 1;
}

static void connect_adapter(struct elm327_session *s, const char *address, char *reply,
                            elm327_notify notify, void *client, int legacy)
{
    char report[512];
    close_tty(s);
    if (bluetooth_off(s, address, reply, legacy))
        return;
    if (address != s->address)
        snprintf(s->address, sizeof s->address, "%s", address);
    if (!legacy)
        notify(client, "connecting");
    if (bt_connect(&s->bt, s->address) < 0) {
        int code = s->bt.last_connection_status;
        if (legacy)
            snprintf(reply, ELM327_REPLY_CAP, "ERR Bluetooth connection failed");
        else if (s->bt.connecting[0])
            status_json(reply, "connecting", address, "Still waiting for the Bluetooth manager. Connect again to check.");
        else {
            snprintf(report, sizeof report, "Bluetooth connection failed (manager status %d)", code);
            status_json(reply, "error", address, report);
        }
        return;
    }
    s->tty = elm327_open(&s->bt, report, sizeof report);
    if (legacy)
        snprintf(reply, ELM327_REPLY_CAP, "%s", report);
    else
        status_json(reply, s->tty >= 0 ? "ready" : "error", address, report);
}

static void select_adapter(struct elm327_session *s, const char *address, char *reply,
                           elm327_notify notify, void *client, int known_address)
{
    if (!bt_valid_address(address) || (s->configured && strcasecmp(address, s->configured) != 0)) {
        status_json(reply, "error", "", "Select a valid Bluetooth address");
        return;
    }
    if (s->address[0] && strcasecmp(s->address, address) != 0 &&
        (s->tty >= 0 || s->bt.connecting[0] || bt_link_status(&s->bt, s->address) == 1)) {
        status_json(reply, "error", s->address, "Disconnect the current adapter before selecting another");
        return;
    }
    if (bluetooth_off(s, address, reply, 0))
        return;
    struct bt_devices paired;
    if (bt_paired(&s->bt, &paired) < 0) {
        status_json(reply, "error", address, "The Bluetooth manager could not list paired devices");
        return;
    }
    if (!has_device(&paired, address)) {
        if (!known_address && !has_device(&s->scanned, address)) {
            status_json(reply, "error", address, "Scan and select a discovered device to start pairing");
            return;
        }
        notify(client, "pairing");
        int result = bt_pair(&s->bt, address);
        if (result != 0) {
            status_json(reply, result > 0 ? "pin-required" : "error", address,
                        result > 0 ? "The Bluetooth adapter requested its PIN" : "Bluetooth pairing failed");
            return;
        }
    }
    connect_adapter(s, address, reply, notify, client, 0);
}

void elm327_command(struct elm327_session *s, const char *command, char reply[ELM327_REPLY_CAP],
                    elm327_notify notify, void *client)
{
    bt_expire_pairing(&s->bt);
    if (strcmp(command, "ATI") == 0 || strcmp(command, "ATRV") == 0) {
        if (s->tty < 0) {
            snprintf(reply, ELM327_REPLY_CAP, "ERR connect first");
        } else if (bt_link_status(&s->bt, s->address) != 1 ||
                   elm327_exchange(s->tty, command, reply, ELM327_REPLY_CAP, 3500) < 0) {
            close_tty(s);
            snprintf(reply, ELM327_REPLY_CAP, "ERR adapter disconnected or timed out");
        }
        return;
    }
    if (strcmp(command, "status") == 0) {
        if (s->bt.pairing[0]) {
            status_json(reply, "pin-required", s->bt.pairing, "Enter the Bluetooth PIN");
        } else if (s->tty >= 0 && bt_link_status(&s->bt, s->address) == 1) {
            status_json(reply, "ready", s->address, "Adapter connected");
        } else {
            close_tty(s);
            status_json(reply, s->bt.connecting[0] ? "connecting" : "disconnected", s->address, "");
        }
        return;
    }
    if (strcmp(command, "list") == 0) {
        struct bt_devices paired;
        if (bt_paired(&s->bt, &paired) < 0)
            status_json(reply, "error", "", "The Bluetooth manager could not list paired devices");
        else
            list_json(reply, &paired, &paired, "paired-devices");
        return;
    }
    if (strncmp(command, "pin ", 4) == 0) {
        char address[BT_ADDRESS_LEN];
        memcpy(address, s->bt.pairing, sizeof address);
        int result = bt_pin(&s->bt, command + 4);
        if (result == 0) {
            connect_adapter(s, address, reply, notify, client, 0);
        } else {
            status_json(reply, result == -2 ? "pin-required" : "error", address,
                        result == -2 ? "Enter a PIN of 1 to 16 digits" : "No PIN request is pending or pairing failed");
        }
        return;
    }
    if (s->bt.pairing[0]) {
        status_json(reply, "pin-required", s->bt.pairing, "Finish the pending Bluetooth pairing first");
        return;
    }
    if (strcmp(command, "scan") == 0) {
        if (s->tty >= 0 || s->bt.connecting[0]) {
            status_json(reply, "error", s->address, "Disconnect the current adapter before scanning");
        } else if (!bluetooth_off(s, "", reply, 0)) {
            struct bt_devices paired;
            notify(client, "scanning");
            if (bt_scan(&s->bt, &s->scanned) < 0 || bt_paired(&s->bt, &paired) < 0)
                status_json(reply, "error", "", "Bluetooth scan failed");
            else
                list_json(reply, &s->scanned, &paired, "scan-complete");
        }
    } else if (strncmp(command, "connect ", 8) == 0) {
        select_adapter(s, command + 8, reply, notify, client, 0);
    } else if (strncmp(command, "pair ", 5) == 0) {
        select_adapter(s, command + 5, reply, notify, client, 1);
    } else if (strcmp(command, "connect") == 0 && s->configured) {
        connect_adapter(s, s->configured, reply, notify, client, 1);
    } else if (strcmp(command, "disconnect") == 0) {
        close_tty(s);
        if (s->address[0] && bt_disconnect(&s->bt, s->address) < 0)
            status_json(reply, "error", s->address, "Bluetooth disconnect failed");
        else
            status_json(reply, "disconnected", s->address, "");
    } else if (s->bench && elm327_is_bench_test(command)) {
        if (s->tty < 0 || bt_link_status(&s->bt, s->address) != 1) {
            close_tty(s);
            snprintf(reply, ELM327_REPLY_CAP, "ERR connect the adapter first");
        } else {
            const char *saved = strchr(command, ' ') + 1;
            int result;
            if (strncmp(command, "test-emfc-b6 ", sizeof "test-emfc-b6 " - 1) == 0)
                result = elm327_test_emfc_b6(&s->diag, s->tty, saved, reply, ELM327_REPLY_CAP);
            else
                result = elm327_test_emfc_b1(&s->diag, s->tty, saved, reply, ELM327_REPLY_CAP);
            if (result < 0)
                close_tty(s);
        }
    } else if (elm327_is_diagnostic(command)) {
        if (s->tty < 0) {
            snprintf(reply, ELM327_REPLY_CAP, "ERR connect first");
        } else if (bt_link_status(&s->bt, s->address) != 1) {
            close_tty(s);
            snprintf(reply, ELM327_REPLY_CAP, "ERR adapter disconnected; reconnect");
        } else if (elm327_diagnostic(&s->diag, s->tty, command, reply, ELM327_REPLY_CAP) < 0) {
            close_tty(s);
        }
    } else {
        snprintf(reply, ELM327_REPLY_CAP, "ERR unsupported command");
    }
}
