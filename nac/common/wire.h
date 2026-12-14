#ifndef NAC_DBUS_WIRE_H
#define NAC_DBUS_WIRE_H

#include <stddef.h>
#include <stdint.h>

struct dbus_bus { int fd; uint32_t serial; };
struct dbus_buffer { unsigned char data[4096]; size_t size; int bad; };
struct rd { const unsigned char *d; size_t n, i; int bad; };
struct dbus_message {
    unsigned type;
    uint32_t reply_serial;
    char member[128], interface[128], path[256], sender[128], signature[128];
    char error[128];  /* an error reply's name */
    unsigned char *data;
    struct rd body;
};

int dbus_open(struct dbus_bus *bus);
/* A peer-to-peer connection to address ("unix:path=..."): authenticated, no Hello;
 * dbus_call with destination NULL on it. */
int dbus_open_peer(struct dbus_bus *bus, const char *address);
void dbus_close(struct dbus_bus *bus);
int dbus_add_match(struct dbus_bus *bus, const char *rule);
int dbus_call(struct dbus_bus *bus, const char *destination, const char *path,
              const char *interface, const char *member, const char *signature,
              const struct dbus_buffer *body, struct dbus_message *reply);
/* dbus_call that also says why it failed, in why (when not NULL): the send
 * failed, no reply within 3 s, the connection closed, or the error reply's name
 * and message. why is "" after a success. */
int dbus_call_why(struct dbus_bus *bus, const char *destination, const char *path,
                  const char *interface, const char *member, const char *signature,
                  const struct dbus_buffer *body, struct dbus_message *reply,
                  char *why, size_t why_size);
/* Returns 1 for a message, 0 at the deadline, or -1 for a failed connection. */
int dbus_read(struct dbus_bus *bus, struct dbus_message *message, int timeout_ms);
void dbus_free(struct dbus_message *message);
void dbus_pad(struct dbus_buffer *b, size_t alignment);
/* Overwrites 4 bytes already written at offset (an array length known only at the end). */
void dbus_set_u32(struct dbus_buffer *b, size_t offset, uint32_t value);
void dbus_put_u32(struct dbus_buffer *b, uint32_t value);
void dbus_put_string(struct dbus_buffer *b, const char *value);
void dbus_put_bytes(struct dbus_buffer *b, const unsigned char *value, size_t count);
void dbus_align(struct rd *r, size_t alignment);
uint32_t dbus_u32(struct rd *r);
unsigned dbus_byte(struct rd *r);
const unsigned char *dbus_bytes(struct rd *r, size_t *count);
const char *dbus_string(struct rd *r);
struct rd dbus_array(struct rd *r, size_t element_alignment);

#endif
