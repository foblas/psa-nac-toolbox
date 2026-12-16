/* Keeps the NAC's own navigation from writing to the car's displays while
 * Android Auto guides (ANDROID_AUTO.md, "The NAC's own navigation writes over
 * ours"). NavigationApp goes on sending "no guidance" and the current street as
 * the car moves, in the same signals as ours.
 *
 * Each of its display messages goes out through a small send() in
 * libAfwNavExport.so, with one call in it to the common EventMessage::send().
 * Muted, that call is a NOP in NavigationApp's memory, in four of them: 0x169,
 * and 0x229's street, pop-up and lanes. The send() then reports an error, which
 * nothing looks at. One aligned instruction each, BL <-> NOP, a change ARM
 * allows under a running program. Nothing on the disk changes and NavigationApp
 * isn't restarted; a restart or a reboot brings its own code back.
 *
 * Only done when every word checked is what firmware 42.01.72.32 has there. */
#ifndef APPSERVER_NAVMUTE_H
#define APPSERVER_NAVMUTE_H

#define NAVMUTE_PROCESS "NavigationApp"
#define NAVMUTE_LIBRARY "/libAfwNavExport.so"
#define NAVMUTE_SITES 4

/* where each send() starts in the library, and the call in it (at NAVMUTE_CALL) */
struct navmute_site { unsigned start, call; };
extern const struct navmute_site navmute_sites[NAVMUTE_SITES];
#define NAVMUTE_CALL 0x28
#define NAVMUTE_NOP 0xe320f000u

/* on: mute it, or unmute it. 2 when that changed something, 1 when it was so
 * already, 0 when it can't be done (not running, another firmware): *why then
 * says so. Looks the process up each time, so calling it again finds a
 * restarted one. */
int navmute_set(int on, const char **why);

/* The speed limit in 0x1E9 (speedlimit.h). NavigationApp sends its own limit
 * again with every other change in that message; InfoNav2Msg::setAdvisedSpeed()
 * takes it in one instruction, "mov r7, r1". With value 0-255 that becomes
 * "mov r7, #value": from then on it sends ours, and the message's other parts
 * (speed cameras) as before. Negative: its own limit again. Same checks, same
 * results as navmute_set. */
#define NAVSPEED_AT 0x17040
#define NAVSPEED_OWN 0xe1a07001u
#define NAVSPEED_OURS 0xe3a07000u       /* | the value */
int navspeed_set(int value, const char **why);

/* Undoes both, and refuses to do them from then on: the service is ending */
void navmute_end(void);

#endif
