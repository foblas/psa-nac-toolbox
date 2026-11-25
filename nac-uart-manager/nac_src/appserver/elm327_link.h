#ifndef NAC_ELM327_LINK_H
#define NAC_ELM327_LINK_H

/*
 * The ELM327 link, kept ready without help. elm327_link_ensure() works through the problems
 * seen on the bench until the adapter answers or the deadline passes:
 *   Bluetooth off (after a boot)            -> switch it on
 *   which adapter                           -> -E address, else the remembered one, else the only
 *                                              paired SPP device, else a paired OBD-like name
 *   not paired                              -> pair, answering the PIN request (elm327.conf)
 *   SPP endpoint missing (after a boot)     -> targeted discovery, retried
 *   connect unanswered (btsvc stuck)        -> retry, then switch Bluetooth off and on once
 *   connect refused                         -> retry; "busy with another device or out of range"
 *   link up but the adapter silent          -> reconnect, then forget and pair again (a PC
 *                                              replaced the pairing the adapter keeps)
 * The adapter that worked is remembered in the settings file.
 */

#include <stddef.h>

#include "bluetooth.h"
#include "elm327_diag.h"

#define ELM327_CONF "/Data/mnt-wt/custom/etc/elm327.conf"
#define ELM327_DEFAULT_PIN "1234"

struct elm327_link {
    struct bt_session bt;
    int bt_open;
    int tty;                       /* the adapter's pty, open while ready */
    struct elm327_diag diag;
    const char *configured;        /* -E address, or NULL */
    const char *conf;              /* settings file */
    char address[BT_ADDRESS_LEN];  /* the adapter in use */
    char status[200];              /* the last step or problem, for the log and clients */
    long long checked;             /* when the idle check last ran */
};

typedef void (*elm327_link_log)(const char *message);

void elm327_link_init(struct elm327_link *link, const char *configured, const char *conf);
/* Within budget_ms: 0 when the adapter answers (link->tty open), else -1 with the reason in
 * link->status. */
int elm327_link_ensure(struct elm327_link *link, int budget_ms, elm327_link_log log);
/* While nobody uses the adapter: checks a ready link (at most every interval_ms) and closes
 * the tty when it stopped answering, so the next ensure repairs it. */
void elm327_link_check(struct elm327_link *link, int interval_ms);
/* After a client saw the adapter stop answering. */
void elm327_link_lost(struct elm327_link *link);
void elm327_link_close(struct elm327_link *link);

/* Testable parts. Settings: "address=XX:XX:XX:XX:XX:XX" and "pin=NNNN" lines; missing
 * values stay as they are. 0 when the file was read. */
int elm327_conf_read(const char *path, char address[BT_ADDRESS_LEN], char pin[17]);
/* Rewrites the address line, keeping the other lines. 0 on success. */
int elm327_conf_write_address(const char *path, const char *address);
/* The adapter to use from the paired devices: the only one offering SPP, else the only one
 * named like an OBD adapter. 0 with the address, -1 if none or ambiguous. */
int elm327_choose_adapter(const struct bt_devices *paired, char address[BT_ADDRESS_LEN]);

#endif
