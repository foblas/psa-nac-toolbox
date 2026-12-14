#include "bluetooth.h"

#include <stdio.h>
#include <string.h>
#include <strings.h>
#include <time.h>

#define MANAGER "com.contiautomotive.Bluetooth.Manager"
#define SERVICE "com.contiautomotive.Bluetooth.MgrService"
#define MANAGER_PATH "/com/contiautomotive/Bluetooth/BtObject"
#define SERIAL "com.contiautomotive.Serial.Manager"
#define SERIAL_PATH "/com/contiautomotive/Serial/Manager/BtSppObject"
#define DEVICE "com.contiautomotive.Serial.Device"
#define COM1 "/com/contiautomotive/serial/spp/local/COM1"
#define SPP 4353
#define PEER_CAP 96
#define CONNECT_WAIT_MS 42000

static long long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int from_address(const char *address, unsigned char bytes[6])
{
    if (strlen(address) != 17)
        return -1;
    for (size_t i = 0; i < 6; i++) {
        if ((i != 5 && address[3 * i + 2] != ':') ||
            strspn(address + 3 * i, "0123456789abcdefABCDEF") != 2)
            return -1;
        unsigned value;
        sscanf(address + 3 * i, "%2x", &value);
        bytes[5 - i] = (unsigned char)value;
    }
    return 0;
}

int bt_valid_address(const char *address)
{
    unsigned char bytes[6];
    return from_address(address, bytes) == 0;
}

static void to_address(const unsigned char bytes[6], char address[BT_ADDRESS_LEN])
{
    snprintf(address, BT_ADDRESS_LEN, "%02X:%02X:%02X:%02X:%02X:%02X",
             bytes[5], bytes[4], bytes[3], bytes[2], bytes[1], bytes[0]);
}

static int peer_for(const char *address, char peer[PEER_CAP])
{
    unsigned char a[6];
    if (from_address(address, a) < 0)
        return -1;
    snprintf(peer, PEER_CAP, "/com/contiautomotive/serial/spp/%02X%02X%02X%02X%02X%02X/SPP_slave",
             a[0], a[1], a[2], a[3], a[4], a[5]);
    return 0;
}

static int manager(struct bt_session *bt, const char *method, const char *sig,
                   const struct dbus_buffer *body, struct dbus_message *reply)
{
    return dbus_call(&bt->command, SERVICE, MANAGER_PATH, MANAGER, method, sig, body, reply);
}

static int port_call(struct bt_session *bt, const char *method, struct dbus_message *reply)
{
    return dbus_call(&bt->command, SERVICE, COM1, DEVICE, method, NULL, NULL, reply);
}

static int port_string(struct bt_session *bt, const char *method, char *result, size_t size)
{
    struct dbus_message m;
    if (port_call(bt, method, &m) < 0)
        return -1;
    const char *value = strcmp(m.signature, "s") == 0 ? dbus_string(&m.body) : NULL;
    int valid = value && strlen(value) < size;
    if (valid)
        memcpy(result, value, strlen(value) + 1);
    dbus_free(&m);
    return valid ? 0 : -1;
}

int bt_tty(struct bt_session *bt, char *name, size_t size)
{
    return port_string(bt, "GetName", name, size);
}

int bt_link_status(struct bt_session *bt, const char *address)
{
    char peer[PEER_CAP], selected[PEER_CAP];
    struct dbus_message m;
    if (peer_for(address, peer) < 0 || port_call(bt, "GetStatus", &m) < 0)
        return -1;
    uint32_t up = dbus_u32(&m.body);
    int valid = !m.body.bad && strcmp(m.signature, "b") == 0;
    dbus_free(&m);
    if (!valid)
        return -1;
    if (!up)
        return 0;
    if (port_string(bt, "GetPeer", selected, sizeof selected) < 0)
        return -1;
    if (!*selected)
        return 0;
    return strcmp(selected, peer) == 0 ? 1 : -1;
}

int bt_enabled(struct bt_session *bt)
{
    struct dbus_message m;
    if (manager(bt, "GetBluetoothStatus", NULL, NULL, &m) < 0)
        return -1;
    uint32_t on = dbus_u32(&m.body);
    int valid = !m.body.bad && strcmp(m.signature, "b") == 0;
    dbus_free(&m);
    return valid ? on != 0 : -1;
}

int bt_open(struct bt_session *bt)
{
    *bt = (struct bt_session){.command.fd = -1, .events.fd = -1, .last_connection_status = -1};
    if (dbus_open(&bt->command) == 0 && dbus_open(&bt->events) == 0 &&
        dbus_add_match(&bt->events, "type='signal',sender='" SERVICE "'") == 0)
        return 0;
    bt_close(bt);
    return -1;
}

static int address_method(struct bt_session *bt, const char *method, const char *address)
{
    unsigned char bytes[6];
    if (from_address(address, bytes) < 0)
        return -1;
    struct dbus_buffer body = {0};
    dbus_put_bytes(&body, bytes, sizeof bytes);
    dbus_put_u32(&body, SPP);
    return manager(bt, method, "ayu", &body, NULL);
}

int bt_disconnect(struct bt_session *bt, const char *address)
{
    /* COM1 can belong to an external consumer. Never disconnect another peer. */
    int status = bt_link_status(bt, address);
    int pending = strcasecmp(bt->connecting, address) == 0;
    if (status == 0 && !pending)
        return 0;
    if (status < 0 || address_method(bt, "Disconnect", address) < 0)
        return -1;
    if (!pending)
        snprintf(bt->connecting, sizeof bt->connecting, "%s", address);
    long long deadline = now_ms() + 4000;
    while (now_ms() < deadline) {
        status = bt_link_status(bt, address);
        if (status != 1)
            break;
        struct timespec delay = {.tv_nsec = 100000000};
        nanosleep(&delay, NULL);
    }
    if (status != 0)
        return -1;
    bt->connecting[0] = '\0';
    return 0;
}

void bt_close(struct bt_session *bt)
{
    if (bt->connecting[0]) {
        char address[BT_ADDRESS_LEN];
        memcpy(address, bt->connecting, sizeof address);
        bt_disconnect(bt, address);
    }
    dbus_close(&bt->events);
    dbus_close(&bt->command);
}

static int read_devices(struct dbus_message *message, size_t extra_fields, struct bt_devices *devices)
{
    struct rd list = dbus_array(&message->body, 8);
    while (list.i < list.n && !list.bad) {
        dbus_align(&list, 8);
        const char *name = dbus_string(&list);
        size_t length;
        const unsigned char *bytes = dbus_bytes(&list, &length);
        dbus_array(&list, 1); /* device class */
        struct rd services = dbus_array(&list, 4);
        int spp = 0;
        while (services.i < services.n && !services.bad)
            spp |= dbus_u32(&services) == SPP;
        for (size_t i = 0; i < extra_fields; i++)
            dbus_u32(&list);
        if (list.bad || services.bad)
            return -1;
        if (!name || length != 6 || devices->count == BT_DEVICE_LIMIT)
            continue;
        char address[BT_ADDRESS_LEN];
        to_address(bytes, address);
        size_t i;
        for (i = 0; i < devices->count; i++) {
            if (strcmp(devices->items[i].address, address) == 0)
                break;
        }
        if (i == devices->count)
            devices->count++;
        struct bt_device *device = &devices->items[i];
        memcpy(device->address, address, sizeof address);
        size_t name_size = strlen(name);
        if (name_size >= sizeof device->name) {
            name_size = sizeof device->name - 1;
            while (((unsigned char)name[name_size] & 0xc0) == 0x80)
                name_size--;
        }
        memcpy(device->name, name, name_size);
        device->name[name_size] = '\0';
        device->spp = spp;
    }
    return list.bad ? -1 : 0;
}

int bt_paired(struct bt_session *bt, struct bt_devices *devices)
{
    devices->count = 0;
    struct dbus_message m;
    if (manager(bt, "GetDeviceList", NULL, NULL, &m) < 0)
        return -1;
    int result = strcmp(m.signature, "a(sayayauuuuuuuu)") == 0 ? read_devices(&m, 7, devices) : -1;
    dbus_free(&m);
    return result;
}

static int discover(struct bt_session *bt, unsigned service, const unsigned char address[6], unsigned seconds)
{
    struct dbus_buffer body = {0};
    const unsigned char no_name = 0;
    dbus_put_u32(&body, service);
    dbus_put_bytes(&body, &no_name, 1);
    dbus_put_bytes(&body, address, 6);
    dbus_put_u32(&body, seconds);
    return manager(bt, "Discover", "uayayu", &body, NULL);
}

static int is_event(struct dbus_message *m, const char *member, const char *signature)
{
    return m->type == 4 && strcmp(m->interface, MANAGER) == 0 && strcmp(m->path, MANAGER_PATH) == 0 &&
           strcmp(m->member, member) == 0 && strcmp(m->signature, signature) == 0;
}

static int next(struct bt_session *bt, struct dbus_message *message, long long deadline, int step)
{
    long long left = deadline - now_ms();
    if (left <= 0)
        return 0;
    return dbus_read(&bt->events, message, left < step ? (int)left : step);
}

static void clear_events(struct bt_session *bt)
{
    long long deadline = now_ms() + 80;
    struct dbus_message message;
    while (next(bt, &message, deadline, 10) == 1)
        dbus_free(&message);
}

int bt_scan(struct bt_session *bt, struct bt_devices *devices)
{
    unsigned char any[6] = {0};
    devices->count = 0;
    clear_events(bt);
    if (discover(bt, 0, any, 30) < 0)
        return -1;
    long long deadline = now_ms() + 33000;
    struct dbus_message m;
    int status;
    while ((status = next(bt, &m, deadline, 33000)) == 1) {
        if (is_event(&m, "DiscoverStatus", "a(sayayau)")) {
            int result = read_devices(&m, 0, devices);
            dbus_free(&m);
            return result;
        }
        dbus_free(&m);
    }
    manager(bt, "CancelDiscovery", NULL, NULL, NULL);
    return -1;
}

static int matches_address(struct rd *r, const char *address)
{
    size_t n;
    const unsigned char *bytes = dbus_bytes(r, &n);
    unsigned char target[6];
    return bytes && n == 6 && from_address(address, target) == 0 && memcmp(bytes, target, n) == 0;
}

static int await_pair(struct bt_session *bt, int allow_pin)
{
    struct dbus_message m;
    while (next(bt, &m, bt->pair_deadline, 30000) == 1) {
        dbus_align(&m.body, 8);
        unsigned result = dbus_u32(&m.body);
        int pin = is_event(&m, "AuthenticationNotification", "(uayayb)");
        int status = is_event(&m, "AuthenticationStatus", "(uay)");
        int ours = (pin || status) && matches_address(&m.body, bt->pairing);
        int pin_required = 0;
        if (ours && pin) {
            dbus_array(&m.body, 1); /* suggested passkey */
            pin_required = dbus_u32(&m.body) == 1 && !m.body.bad;
        }
        dbus_free(&m);
        if (pin_required && allow_pin && result == 0)
            return 1;
        if (ours && status) {
            bt->pairing[0] = '\0';
            return result == 0 ? 0 : -1;
        }
    }
    bt->pairing[0] = '\0';
    return -1;
}

int bt_pair(struct bt_session *bt, const char *address)
{
    unsigned char bytes[6];
    if (from_address(address, bytes) < 0)
        return -1;
    clear_events(bt);
    struct dbus_buffer body = {0};
    dbus_put_u32(&body, SPP);
    dbus_put_bytes(&body, bytes, sizeof bytes);
    dbus_put_u32(&body, 30);
    dbus_put_bytes(&body, NULL, 0);
    if (manager(bt, "Authenticate", "uayuay", &body, NULL) < 0)
        return -1;
    snprintf(bt->pairing, sizeof bt->pairing, "%s", address);
    bt->pair_deadline = now_ms() + 30000;
    return await_pair(bt, 1);
}

void bt_expire_pairing(struct bt_session *bt)
{
    if (bt->pairing[0] && now_ms() >= bt->pair_deadline)
        bt->pairing[0] = '\0';
}

int bt_pin(struct bt_session *bt, const char *pin)
{
    unsigned char bytes[6];
    bt_expire_pairing(bt);
    if (from_address(bt->pairing, bytes) < 0)
        return -1;
    size_t length = strlen(pin);
    if (length < 1 || length > 16 || strspn(pin, "0123456789") != length)
        return -2;
    struct dbus_buffer body = {0};
    dbus_put_bytes(&body, bytes, sizeof bytes);
    dbus_put_bytes(&body, (const unsigned char *)pin, length);
    int sent = manager(bt, "SendPasskey", "ayay", &body, NULL);
    explicit_bzero(body.data, body.size);
    if (sent < 0) {
        bt->pairing[0] = '\0';
        return -1;
    }
    return await_pair(bt, 0);
}

static int peer_exists(struct bt_session *bt, const char *peer)
{
    struct dbus_message m;
    if (dbus_call(&bt->command, SERVICE, SERIAL_PATH, SERIAL, "GetDevices", NULL, NULL, &m) < 0)
        return -1;
    struct rd list = dbus_array(&m.body, 4);
    int found = 0;
    while (list.i < list.n && !list.bad) {
        const char *name = dbus_string(&list);
        if (name && strcmp(name, peer) == 0)
            found = 1;
    }
    int valid = !list.bad && strcmp(m.signature, "as") == 0;
    dbus_free(&m);
    return valid ? found : -1;
}

static int discover_peer(struct bt_session *bt, const char *address, const char *peer)
{
    int exists = peer_exists(bt, peer);
    if (exists != 0)
        return exists == 1 ? 0 : -1;
    unsigned char bytes[6];
    if (from_address(address, bytes) < 0 || discover(bt, SPP, bytes, 15) < 0)
        return -1;
    long long deadline = now_ms() + 16000;
    while (now_ms() < deadline) {
        struct dbus_message m;
        int status = next(bt, &m, deadline, 500);
        if (status == 1)
            dbus_free(&m);
        if (status < 0 || (exists = peer_exists(bt, peer)) != 0)
            break;
    }
    manager(bt, "CancelDiscovery", NULL, NULL, NULL);
    return exists == 1 ? 0 : -1;
}

/* Returns 1 for ready, 0 for a terminal failure, -1 if completion is unknown. */
static int await_link_until(struct bt_session *bt, const char *address, long long deadline)
{
    struct dbus_message m;
    while (now_ms() < deadline) {
        int status = next(bt, &m, deadline, 1000);
        int terminal = 0;
        if (status < 0)
            return -1;
        if (status == 1) {
            if (is_event(&m, "ConnectionStatus", "(uayu)")) {
                unsigned code = dbus_u32(&m.body);
                if (matches_address(&m.body, address) && dbus_u32(&m.body) == SPP) {
                    bt->last_connection_status = (int)code;
                    terminal = code == 0 || code == 4 || code == 5 || code == 6;
                }
            }
            dbus_free(&m);
        }
        if (status == 0 || terminal || bt->last_connection_status == 1) {
            int up = bt_link_status(bt, address);
            if (up != 0)
                return up;
        }
        if (terminal)
            return 0;
    }
    return -1;
}

static int await_link(struct bt_session *bt, const char *address)
{
    return await_link_until(bt, address, now_ms() + CONNECT_WAIT_MS);
}

int bt_set_enabled(struct bt_session *bt, int on)
{
    return manager(bt, on ? "Enable" : "Disable", NULL, NULL, NULL);
}

int bt_remove(struct bt_session *bt, const char *address)
{
    unsigned char bytes[6];
    if (from_address(address, bytes) < 0)
        return -1;
    struct dbus_buffer body = {0};
    dbus_put_bytes(&body, bytes, sizeof bytes);
    return manager(bt, "RemoveDevice", "ay", &body, NULL);
}

int bt_prepare_peer(struct bt_session *bt, const char *address)
{
    char peer[PEER_CAP];
    return peer_for(address, peer) < 0 ? -1 : discover_peer(bt, address, peer);
}

int bt_connect_once(struct bt_session *bt, const char *address, int wait_ms)
{
    char peer[PEER_CAP];
    if (peer_for(address, peer) < 0)
        return -1;
    int state = bt_link_status(bt, address);
    if (state == 1)
        return 1;
    struct dbus_buffer body = {0};
    dbus_put_string(&body, COM1);
    dbus_put_string(&body, peer);
    if (dbus_call(&bt->command, SERVICE, SERIAL_PATH, SERIAL, "SelectPeers", "ss", &body, NULL) < 0)
        return -1;
    clear_events(bt);
    bt->last_connection_status = -1;
    if (address_method(bt, "Connect", address) < 0)
        return -1;
    return await_link_until(bt, address, now_ms() + wait_ms);
}

int bt_pair_with_pin(struct bt_session *bt, const char *address, const char *pin)
{
    int result = bt_pair(bt, address);
    if (result == 1)
        result = bt_pin(bt, pin);
    return result == 0 ? 0 : -1;
}

int bt_connect(struct bt_session *bt, const char *address)
{
    char peer[PEER_CAP];
    if (peer_for(address, peer) < 0)
        return -1;
    int state = bt_link_status(bt, address);
    if (state != 0) {
        if (state == 1)
            bt->connecting[0] = '\0';
        return state == 1 ? 0 : -1;
    }
    if (bt->connecting[0]) {
        if (strcasecmp(bt->connecting, address) != 0)
            return -1;
        state = await_link(bt, address);
        if (state < 0)
            return -1;
        bt->connecting[0] = '\0';
        return state == 1 ? 0 : -1;
    }
    if (discover_peer(bt, address, peer) < 0)
        return -1;
    struct dbus_buffer body = {0};
    dbus_put_string(&body, COM1);
    dbus_put_string(&body, peer);
    if (dbus_call(&bt->command, SERVICE, SERIAL_PATH, SERIAL, "SelectPeers", "ss", &body, NULL) < 0)
        return -1;
    for (int attempt = 0; attempt < 2; attempt++) {
        clear_events(bt);
        bt->last_connection_status = -1;
        snprintf(bt->connecting, sizeof bt->connecting, "%s", address);
        if (address_method(bt, "Connect", address) < 0)
            return -1;
        state = await_link(bt, address);
        if (state < 0)
            return -1;
        bt->connecting[0] = '\0';
        if (state == 1)
            return 0;
        /* A failed attempt can clear the peer association on COM1. */
        if (attempt == 0 && dbus_call(&bt->command, SERVICE, SERIAL_PATH, SERIAL,
                                      "SelectPeers", "ss", &body, NULL) < 0)
            break;
    }
    return -1;
}
