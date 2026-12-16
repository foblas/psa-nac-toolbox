/* Records the NAC's system log (DLT) while LOG=1 in the Android Auto turns
 * settings, for logs.json to copy (logcopy.h).
 *
 * Why: dlt-daemon keeps the log only until its 10 MB buffer is full, 42 s
 * after boot, and drops everything later unless a client reads it (bench,
 * 2026-12-16). Through it go the services' own logs (the Android Auto
 * service's reason for ending a session), the kernel's messages (USB) and the
 * journal. About 35 KB/s, a fifth of that compressed.
 *
 * dlt-receive writes DLTLOG_DIR/syslog-NNNN.dlt; a full one is compressed to
 * .dlt.gz and the oldest go when there are too many. The NAC's firewall
 * rejects dlt-daemon's port even on the loopback, so it is opened there, for
 * "lo" only, while recording. DLT's timestamps are the uptime, as "t" in the
 * apps' logs.
 *
 * It looks after itself: the receiver is started again when it ends or writes
 * nothing, the firewall rules when they are gone, and it pauses while /tmp is
 * nearly full. */
#ifndef APPSERVER_DLTLOG_H
#define APPSERVER_DLTLOG_H

#define DLTLOG_DIR "/tmp/nac-syslog"

/* Starts the thread. root: "" on the NAC, a folder to take for / in tests
 * (with NAC_DLT_SEGMENT and NAC_DLT_TOTAL, the limits in bytes). */
void dltlog_start(const char *conf_path, const char *root);

/* At the end of the service: stops recording and closes the port again */
void dltlog_stop(void);

/* No file is compressed, renamed or removed in between (recording goes on) */
void dltlog_hold(void);
void dltlog_release(void);

#endif
