#ifndef NAC_BLUETOOTH_H
#define NAC_BLUETOOTH_H

#include "../../../common/wire.h"

#define BT_DEVICE_LIMIT 48
#define BT_ADDRESS_LEN 18

struct bt_device { char name[96]; char address[BT_ADDRESS_LEN]; int spp; };
struct bt_devices { struct bt_device items[BT_DEVICE_LIMIT]; size_t count; };
struct bt_session {
    struct dbus_bus command, events;
    char connecting[BT_ADDRESS_LEN];
    char pairing[BT_ADDRESS_LEN];
    long long pair_deadline;
    int last_connection_status;
};

int bt_valid_address(const char *address);
int bt_open(struct bt_session *bt);
void bt_close(struct bt_session *bt);
int bt_paired(struct bt_session *bt, struct bt_devices *devices);
int bt_scan(struct bt_session *bt, struct bt_devices *devices);
/* Pair result: 1 = PIN requested, 0 = paired, -1 = failed. */
int bt_pair(struct bt_session *bt, const char *address);
/* PIN result: 0 = paired, -1 = failed, -2 = invalid PIN (can retry). */
int bt_pin(struct bt_session *bt, const char *pin);
void bt_expire_pairing(struct bt_session *bt);
int bt_connect(struct bt_session *bt, const char *address);
int bt_disconnect(struct bt_session *bt, const char *address);
int bt_link_status(struct bt_session *bt, const char *address);
/* 1 = Bluetooth on, 0 = off (the manager then rejects every call: "chip is in sleep mode"),
 * -1 = unknown. The NAC can come up with Bluetooth off, e.g. after a reboot. */
int bt_enabled(struct bt_session *bt);
int bt_tty(struct bt_session *bt, char *name, size_t size);
/* Switches Bluetooth on (1) or off (0): the manager's Enable / Disable. 0 when accepted. */
int bt_set_enabled(struct bt_session *bt, int on);
/* Forgets a pairing. 0 when the manager accepted it. */
int bt_remove(struct bt_session *bt, const char *address);
/* The adapter's SPP endpoint, found by a targeted discovery when missing (after a boot).
 * 0 when it exists. */
int bt_prepare_peer(struct bt_session *bt, const char *address);
/* One SelectPeers + Connect. 1 = link up, 0 = refused (the manager's final status), -1 = no
 * answer within wait_ms (the manager may be stuck). */
int bt_connect_once(struct bt_session *bt, const char *address, int wait_ms);
/* Pairs and answers the PIN request. 0 when paired. */
int bt_pair_with_pin(struct bt_session *bt, const char *address, const char *pin);

#endif
