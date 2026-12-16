/* Runs the NAC's own programs (mount, iptables, dlt-receive, gzip, ...). */
#ifndef APPSERVER_CHILD_H
#define APPSERVER_CHILD_H

#include <sys/types.h>

/* Starts program with argv, its output in out (-1: thrown away), niced by
 * nice. It is stopped when the thread that started it ends. -1: not started. */
pid_t child_start(const char *program, char *const argv[], int out, int nice);

/* Waits up to seconds (then kills it): its exit code, -1 when it was killed */
int child_wait(pid_t pid, int seconds);

/* Whether it has ended; child_wait still has to be called for it */
int child_ended(pid_t pid);

/* child_start and child_wait */
int child_run(const char *program, char *const argv[], int out, int nice, int seconds);

#endif
