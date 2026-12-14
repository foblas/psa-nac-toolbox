#ifndef NAC_ELM327_DIAG_H
#define NAC_ELM327_DIAG_H

#include <stddef.h>

struct elm327_diag { int selected; };

/* Returns 1 if handled, 0 for other commands, or -1 if the serial session was lost. */
int elm327_diagnostic(struct elm327_diag *diag, int tty, const char *command,
                     char *reply, size_t capacity);
int elm327_is_diagnostic(const char *command);
int elm327_test_emfc_b1(struct elm327_diag *diag, int tty, const char *saved,
                       char *reply, size_t capacity);
int elm327_test_emfc_b6(struct elm327_diag *diag, int tty, const char *saved,
                       char *reply, size_t capacity);
/* The adapter provides indexed text blocks in CAN auto-format mode. */
int elm327_parse_reply(char *text, const char *request, char *reply, size_t capacity);

#endif
