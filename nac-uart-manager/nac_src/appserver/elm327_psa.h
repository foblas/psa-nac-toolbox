#ifndef NAC_ELM327_PSA_H
#define NAC_ELM327_PSA_H

/*
 * The bridge's diagnostic text protocol (arduino-psa-diag, the ESP32's /ws) on top of the
 * ELM327, so PyPSADiag's WebSocket mode can telecode through the NAC:
 *   >TX:RX        select the ECU (11-bit physical IDs)          -> OK
 *   KK / KU / S   Tester Present every 2 s (KWP 3E / UDS 3E00) on / off -> OK
 *   :PIN:SV:SS    open session SS, ask seed SV, answer with the PSA key (the replies stream)
 *   V T W U N X R ? accepted for compatibility (no LIN, no raw frames, no dump)
 *   <hex>         one request; every ECU reply is sent back as an "XXXX\r\n" message
 * Errors are the bridge's own: the bytes 7F 00 00 and CRLF.
 */

#include <stddef.h>
#include <stdint.h>

#include "elm327_diag.h"

#define ELM327_PSA_KEEPALIVE_MS 2000

struct elm327_psa {
    int keepalive;        /* 0 = off, 'K' (KWP 3E) or 'U' (UDS 3E00) */
    int unlocking;        /* a seed was asked for: no Tester Present until the key is sent */
    unsigned tx, rx;      /* the selected ECU */
    long long last;       /* monotonic ms of the last request to the ECU */
};

/* Sends one message to the client (binary-safe: the error contains NULs). */
typedef void (*elm327_psa_emit)(void *client, const char *data, size_t length);

void elm327_psa_init(struct elm327_psa *psa);
/* Returns -1 when the adapter stopped answering (the caller ends the session), else 0. */
int elm327_psa_command(struct elm327_psa *psa, struct elm327_diag *diag, int tty, const char *command,
                       elm327_psa_emit emit, void *client);
/* Sends Tester Present when it is on and due. Returns -1 when the adapter stopped answering. */
int elm327_psa_idle(struct elm327_psa *psa, struct elm327_diag *diag, int tty);

/* PSA seed/key (the bridge's PsaSeedKey.cpp and PyPSADiag's SeedKeyAlgorithm). */
uint32_t elm327_psa_key(uint16_t pin, uint32_t seed);
/* ECU messages in the adapter's text (CAN auto-formatting on, headers off), one per line in
 * out as uppercase hex. Returns 0, or -1 with the adapter's error in out. */
int elm327_psa_messages(char *text, char *out, size_t capacity);
/* The same for raw frames (auto-formatting off): single frames only, PCI removed. */
int elm327_psa_raw_messages(char *text, char *out, size_t capacity);
/* ISO-TP first and consecutive frames for a request of more than 7 bytes (hex, 16 digits each,
 * the last padded with 00). Returns the frame count, or 0 if hex is not 8..4095 bytes. */
size_t elm327_psa_frames(const char *hex, char (*frames)[17], size_t max);

#endif
