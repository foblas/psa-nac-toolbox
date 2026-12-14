#ifndef NAC_ELM327_H
#define NAC_ELM327_H

#include <stddef.h>

struct bt_session;
int elm327_exchange(int fd, const char *command, char *reply, size_t size, int timeout_ms);
/* A transmit-only CAN frame may return just the prompt. */
int elm327_exchange_no_reply(int fd, const char *frame, char *reply, size_t size, int timeout_ms);
/* Returns an open tty or -1. The caller owns the tty until disconnect. */
int elm327_open(struct bt_session *bt, char *reply, size_t size);

#endif
