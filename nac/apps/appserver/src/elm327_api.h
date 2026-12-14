#ifndef NAC_ELM327_API_H
#define NAC_ELM327_API_H

#include "bluetooth.h"
#include "elm327_diag.h"

#define ELM327_REPLY_CAP 16384

struct elm327_session {
    struct bt_session bt;
    struct bt_devices scanned;
    char address[BT_ADDRESS_LEN];
    const char *configured;
    struct elm327_diag diag;
    int tty;
    int bench;
};

typedef void (*elm327_notify)(void *client, const char *state);
int elm327_session_open(struct elm327_session *session, const char *configured, int bench);
void elm327_session_close(struct elm327_session *session);
int elm327_is_bench_test(const char *command);
void elm327_command(struct elm327_session *session, const char *command,
                    char reply[ELM327_REPLY_CAP], elm327_notify notify, void *client);

#endif
